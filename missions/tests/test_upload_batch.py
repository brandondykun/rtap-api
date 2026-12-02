import json
import time
import uuid

import pytest
from django.test import override_settings

from core.models import SiteSettings
from missions.models import Mission, RefusedUpload

from .conftest import client_for, make_mission, make_user, upload

pytestmark = pytest.mark.django_db

URL = "/api/v1/sync/upload/"


def now_ms():
    return int(time.time() * 1000)


def mission_put(mission_id=None, name="Op"):
    t = now_ms()
    return {
        "op": "PUT",
        "type": "missions",
        "id": str(mission_id or uuid.uuid4()),
        "data": {"name": name, "created_at": t, "updated_at": t},
    }


def post_raw(client, body: str):
    return client.generic("POST", URL, body, content_type="application/json")


def test_batch_too_large():
    user = make_user("u@x.com")
    client = client_for(user)
    SiteSettings(max_upload_operations=2).save()
    res = upload(client, [mission_put(), mission_put(), mission_put()])
    assert res.status_code == 413
    assert res.json()["code"] == "batch_too_large"

    SiteSettings(max_upload_bytes=300).save()
    res = upload(client, [mission_put(name="a" * 200), mission_put(name="b" * 200)])
    assert res.status_code == 413
    assert res.json()["code"] == "batch_too_large"

    assert not RefusedUpload.objects.exists()
    assert not Mission.objects.exists()


def test_body_over_django_limit_is_too_large():
    client = client_for(make_user("u@x.com"))
    with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=100):
        res = upload(client, [mission_put(name="a" * 200)])
    assert res.status_code == 413
    assert res.json()["code"] == "batch_too_large"
    assert not RefusedUpload.objects.exists()


def test_malformed_body_is_stored():
    user = make_user("u@x.com")
    res = post_raw(client_for(user), "{not json")
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    refused = RefusedUpload.objects.get()
    assert refused.body == "{not json"
    assert refused.user == user
    assert refused.code == "invalid_operation"
    assert refused.index is None


def test_non_utf8_body_is_stored():
    client = client_for(make_user("u@x.com"))
    res = client.generic("POST", URL, b'{"operations": [\xff]}', content_type="application/json")
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.get().body == '{"operations": [\\xff]}'


def test_nan_is_refused_and_stored():
    body = '{"operations": [{"op": "PATCH", "type": "missions", "id": "%s", "data": {"x": NaN}}]}'
    body = body % uuid.uuid4()
    res = post_raw(client_for(make_user("u@x.com")), body)
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.get().body == body


@pytest.mark.parametrize("body", ['{"ops": []}', '{"operations": {}}', "[]", '"x"'])
def test_missing_operations_is_stored(body):
    res = post_raw(client_for(make_user("u@x.com")), body)
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.get().body == body


def test_unknown_type_or_op():
    user = make_user("u@x.com")
    client = client_for(user)
    bad_type = {"op": "PUT", "type": "secrets", "id": str(uuid.uuid4()), "data": {}}
    res = upload(client, [mission_put(), bad_type])
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert res.json()["data"] == {"index": 1}

    bad_op = {**mission_put(), "op": "UPSERT"}
    res = upload(client, [mission_put(), mission_put(), bad_op])
    assert res.json()["data"] == {"index": 2}

    bad_id = {**mission_put(), "id": "not-a-uuid"}
    res = upload(client, [bad_id])
    assert res.json()["data"] == {"index": 0}

    refused = list(RefusedUpload.objects.order_by("received_at", "index"))
    assert [r.index for r in refused] == [1, 2, 0]
    assert all(r.code == "invalid_operation" for r in refused)
    assert json.loads(refused[0].body)["operations"][1] == bad_type
    assert not Mission.objects.exists()


def test_invalid_data_is_refused():
    client = client_for(make_user("u@x.com"))
    too_long = mission_put(name="n" * 257)
    res = upload(client, [too_long])
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert res.json()["data"] == {"index": 0}
    missing = mission_put()
    del missing["data"]["name"]
    assert upload(client, [missing]).json()["data"] == {"index": 0}
    assert RefusedUpload.objects.count() == 2


def test_null_character_is_refused_and_stored():
    client = client_for(make_user("u@x.com"))
    res = upload(client, [mission_put(name="bad\u0000name")])
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.count() == 1


def test_operation_too_large():
    user = make_user("u@x.com")
    SiteSettings(max_upload_bytes=300).save()
    res = upload(client_for(user), [mission_put(name="a" * 300)])
    assert res.status_code == 422
    assert res.json()["code"] == "operation_too_large"
    assert res.json()["data"] == {"index": 0}
    refused = RefusedUpload.objects.get()
    assert refused.code == "operation_too_large"
    assert json.loads(refused.body)["operations"][0]["data"]["name"] == "a" * 300


def test_all_or_nothing():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    other = make_mission(owner)
    ops = [
        mission_put(),
        mission_put(),
        mission_put(),
        {"op": "PATCH", "type": "missions", "id": str(other.id), "data": {"name": "Mine"}},
    ]
    res = upload(client_for(user), ops)
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    assert res.json()["data"] == {"index": 3}
    assert Mission.objects.count() == 1
    other.refresh_from_db()
    assert other.name == "Op"
    refused = RefusedUpload.objects.get()
    assert json.loads(refused.body) == {"operations": ops}
    assert refused.index == 3


def test_unconfirmed_user_is_refused():
    user = make_user("u@x.com", confirmed=False)
    res = upload(client_for(user), [mission_put()])
    assert res.status_code == 403
    assert not RefusedUpload.objects.exists()
    assert not Mission.objects.exists()


def test_anonymous_is_refused():
    from rest_framework.test import APIClient

    res = upload(APIClient(), [mission_put()])
    assert res.status_code == 401
    assert not RefusedUpload.objects.exists()


def test_empty_batch_is_ok():
    res = upload(client_for(make_user("u@x.com")), [])
    assert res.status_code == 200
    assert res.json() == {"set_aside": []}


def _storable(value: str) -> bool:
    return "\x00" not in value and not any("\ud800" <= ch <= "\udfff" for ch in value)


@pytest.mark.parametrize("name", ["\ud800", "a\udfffb"])
def test_lone_surrogate_is_refused_and_stored(name):
    user = make_user("u@x.com")
    body = json.dumps({"operations": [mission_put(), mission_put(name=name)]})
    assert "\\ud" in body  # escaped in the body text, a lone surrogate once parsed
    res = post_raw(client_for(user), body)
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert res.json()["data"] == {"index": 1}
    refused = RefusedUpload.objects.get()
    assert refused.body == body
    assert not Mission.objects.exists()


def test_lone_surrogate_in_set_aside_patch_is_refused():
    op = {"op": "PATCH", "type": "missions", "id": str(uuid.uuid4()), "data": {"x": "\ud800"}}
    res = post_raw(client_for(make_user("u@x.com")), json.dumps({"operations": [op]}))
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"


def test_null_character_in_envelope_never_reaches_stored_detail():
    op = {**mission_put(), "op": "P\u0000"}
    res = upload(client_for(make_user("u@x.com")), [op])
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert res.json()["data"] == {"index": 0}
    refused = RefusedUpload.objects.get()
    assert _storable(refused.detail)
    assert _storable(refused.body)


def test_store_refusal_makes_every_string_storable():
    from missions.upload import store_refusal

    user = make_user("u@x.com")
    store_refusal(user, "a\x00b\ud800c", "bad\x00code\udc00", 2, "d\x00e\udfff")
    refused = RefusedUpload.objects.get()
    for value in (refused.body, refused.detail, refused.code):
        assert _storable(value)
    assert refused.body == "a\\u0000b\\ud800c"  # escaped, not dropped
    assert refused.detail == "d\\u0000e\\udfff"
    assert refused.index == 2


def test_patch_data_schema_has_no_required_fields():
    from drf_spectacular.generators import SchemaGenerator

    schemas = SchemaGenerator().get_schema(request=None, public=True)["components"]["schemas"]
    assert "required" not in schemas["MissionPatchDataRequest"]
    assert set(schemas["MissionPutDataRequest"]["required"]) == {
        "name",
        "created_at",
        "updated_at",
    }
    variants = {ref["$ref"].rsplit("/", 1)[1] for ref in schemas["OperationRequest"]["oneOf"]}
    assert {
        "MissionPutOperationRequest",
        "MissionPatchOperationRequest",
        "MissionDeleteOperationRequest",
    } <= variants


def test_set_aside_reason_is_an_enum():
    from drf_spectacular.generators import SchemaGenerator

    from missions.upload_serializers import SET_ASIDE_REASONS

    assert set(SET_ASIDE_REASONS) == {
        "row_deleted",
        "mission_deleted",
        "linked_row_deleted",
        "edited_while_lapsed",
        "mission_not_running",
        "no_entitlement",
        "mission_limit",
        "not_covered",
    }
    schemas = SchemaGenerator().get_schema(request=None, public=True)["components"]["schemas"]
    ref = schemas["SetAside"]["properties"]["reason"]
    target = ref["allOf"][0]["$ref"] if "allOf" in ref else ref["$ref"]
    enum = schemas[target.rsplit("/", 1)[1]]
    assert set(enum["enum"]) == set(SET_ASIDE_REASONS)


def test_delete_operations_take_optional_updated_at():
    from drf_spectacular.generators import SchemaGenerator

    schemas = SchemaGenerator().get_schema(request=None, public=True)["components"]["schemas"]
    for prefix in ("Mission", "MapItem", "Overlay", "MapItemOverlay"):
        operation = schemas[f"{prefix}DeleteOperationRequest"]
        assert "data" not in operation["required"]
        data = operation["properties"]["data"]
        target = data["allOf"][0]["$ref"] if "allOf" in data else data["$ref"]
        data_schema = schemas[target.rsplit("/", 1)[1]]
        assert set(data_schema["properties"]) == {"updated_at"}
        assert "required" not in data_schema
