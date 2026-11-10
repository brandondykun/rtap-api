---
name: django-apps
description: Use whenever you add or change a Django app, model, serializer, view, URL, permission or admin registration in this repo. Defines where code lives and the patterns every endpoint follows.
---

# Django apps and endpoints

## Where things live

```text
<app>/
  models.py        # data and invariants
  serializers.py   # the API shape (this IS the contract — see api-contract)
  views.py         # ViewSets / APIViews, thin
  urls.py          # router for the app, included under api/v1/ in config/urls.py
  permissions.py   # object-level rules, when the app needs them
  admin.py         # register every model
  tests/test_*.py
```

Create an app with `uv run python manage.py startapp <name>`, add it to the `# Local` block of
`INSTALLED_APPS`, delete the generated `tests.py` and create `tests/__init__.py`.

## Models

- Records the mobile app creates get `id = models.UUIDField(primary_key=True, default=uuid.uuid4)`
  and accept the client's id on create (the app creates them offline).
- Timestamps: `created_at = DateTimeField(auto_now_add=True)`, `updated_at = DateTimeField(auto_now=True)`.
  Store UTC (`USE_TZ = True`).
- Authorship: shared records carry `created_by` / `updated_by` foreign keys to the user, set from
  `request.user` in the view or serializer, never from the request body.
- Map data is scoped by mission: every map item has a `mission` foreign key, and queries for map
  data always filter by a mission the user belongs to.
- Put invariants in the database (`constraints`, `unique`, `null=False`) as well as in validation.
- Add `__str__` and `class Meta: ordering` where lists are returned.

## Serializers

- Prefer `ModelSerializer` with an explicit `fields` list. Never `fields = "__all__"`.
- Server-owned fields (`created_by`, `updated_at`, ...) go in `read_only_fields`.
- Validation lives in `validate_<field>` / `validate`; raise `serializers.ValidationError`.

## Views

- Prefer `ModelViewSet` (or a narrower mixin set) registered on a `DefaultRouter`. Views stay thin:
  query in `get_queryset`, side effects in `perform_create` / `perform_update` or a service function.
- **`get_queryset` always scopes to the requesting user.** Never return `Model.objects.all()` from an
  authenticated endpoint.
- Avoid N+1 queries: `select_related` / `prefetch_related` in `get_queryset` for anything the
  serializer reads across relations.
- Default permission is `IsAuthenticated` (settings). Add object-level permissions in `permissions.py`.
  Opt out only with an explicit `permission_classes = [AllowAny]`.
- Function views need `@extend_schema` so the schema is accurate (see `core/views.py`).

## URLs

- Each app has `urls.py` with a router; `config/urls.py` includes it under `api/v1/`.
- Resource paths are plural, lowercase, hyphenated (`/api/v1/map-items/`). Name routes so tests can
  `reverse()` them.

## Admin

Register every model with a `ModelAdmin` that sets `list_display` and `search_fields` for the
fields you would look someone up by.
