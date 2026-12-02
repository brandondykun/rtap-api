import json
import math
import uuid

from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.views.auth import ThrottledView
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from core.site_settings import get_site_settings
from missions.upload import apply_batch, ensure_storable, invalid, store_refusal
from missions.upload_serializers import UploadResponseSerializer, UploadSerializer


def _too_large() -> ApiError:
    return ApiError(
        "batch_too_large", "Too much in one upload. Send the operations in smaller batches.", 413
    )


def _content_length(meta) -> int | None:
    try:
        return int(meta.get("CONTENT_LENGTH") or "")
    except ValueError:
        return None


def _as_text(raw: bytes) -> tuple[str, bool]:
    """The body as text, and whether it was valid UTF-8 (a body that isn't is still kept)."""
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="backslashreplace"), False


def _reject_constant(name: str):
    raise ValueError(f"{name} isn't JSON")  # NaN/Infinity: not JSON, and Postgres jsonb refuses it


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} overflows")  # 1e999 is inf, which Postgres jsonb refuses
    return value


def _operations(text: str, utf8: bool) -> list:
    if not utf8:
        raise invalid(None, "The upload isn't UTF-8 JSON.")
    try:
        body = json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        raise invalid(None, "The upload isn't valid JSON.") from None
    if not isinstance(body, dict) or not isinstance(body.get("operations"), list):
        raise invalid(None, "The upload needs an operations list.")
    return body["operations"]


def _size(operation) -> int:
    return len(json.dumps(operation, ensure_ascii=False, separators=(",", ":")).encode())


class SyncUploadView(ThrottledView):
    """Apply one local transaction from a device. Refusals are stored before responding."""

    permission_classes = [IsAuthenticated, IsEmailConfirmed]
    throttle_scope = "sync_upload"
    parser_classes = [JSONParser]  # schema only: the view reads the raw body itself

    @extend_schema(
        request=UploadSerializer,
        responses={
            200: UploadResponseSerializer,
            **error_responses(401, 403, 413, 422, 429),
        },
        tags=["Sync"],
        summary="Upload offline changes",
        description=(
            "Apply one batch of the app's local changes (PUT, PATCH and DELETE operations on"
            " missions, map items, overlays and their links), all or nothing. Ids are the"
            " device's own UUIDs. When two people edit the same field, the later edit wins,"
            " field by field.\n\n"
            "No subscription is needed to edit missions the user belongs to; a member's edit to a"
            " mission that isn't running is set aside (`mission_not_running`). Putting a new"
            " mission on the server needs something to start it with, an active subscription or"
            " an unused Op Pass: otherwise its operations (and those of its rows) are set aside as"
            " `no_entitlement`, and the app keeps the mission on the phone. The same happens, as"
            " `mission_limit`, when the user already hosts `max_hosted_missions` missions (on"
            " `/me/`).\n\n"
            "- **200:** applied. Operations that couldn't apply because of someone else's change"
            " (for example the row was deleted) are listed in `set_aside`; they are stored on the"
            " server, and the app should tell the user.\n"
            "- **413 `batch_too_large`:** nothing applied; resend the same operations in smaller"
            " batches.\n"
            "- **422:** nothing applied; the batch is refused and stored on the server."
            " `data.index` is the refused operation when known. Show the user `detail`.\n"
            "- **422 `mission_departing`:** the user has lost access to the mission. Copy the"
            " mission locally first, then drop the batch and acknowledge the departure."
        ),
    )
    def post(self, request):
        site = get_site_settings()
        length = _content_length(request.META)
        # Django can't read a body over DATA_UPLOAD_MAX_MEMORY_SIZE; anything up to it is read,
        # so a single operation over max_upload_bytes can be stored and refused (splitting
        # can't help it) instead of answered with a 413 the device would retry forever.
        if length is not None and length > settings.DATA_UPLOAD_MAX_MEMORY_SIZE:
            raise _too_large()
        raw = request.body
        over_bytes = len(raw) > site.max_upload_bytes
        text, utf8 = _as_text(raw)
        try:
            operations = _operations(text, utf8)
            if len(operations) > site.max_upload_operations or (over_bytes and len(operations) > 1):
                raise _too_large()
            for index, operation in enumerate(operations):
                ensure_storable(index, operation)
                if _size(operation) > site.max_upload_bytes:
                    raise ApiError(
                        "operation_too_large",
                        f"Operation {index} is bigger than one upload can be.",
                        422,
                        data={"index": index},
                    )
            result = apply_batch(request.user, operations, batch_id=uuid.uuid4())
        except ApiError as exc:
            if exc.status_code == 422:
                index = (exc.data or {}).get("index")
                store_refusal(request.user, text, exc.get_codes(), index, str(exc.detail))
            raise
        return Response(UploadResponseSerializer(result).data)
