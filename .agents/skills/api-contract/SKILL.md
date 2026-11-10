---
name: api-contract
description: Use whenever you add, change or remove an endpoint, serializer field, query parameter or response shape, or when map/ needs updated API types. Covers the OpenAPI schema (drf-spectacular), keeping it accurate, and how breaking changes are handled.
---

# API contract

The contract flows one way: **DRF serializers → OpenAPI schema → generated TypeScript types in
`map/`.** Types in `map/` are never written by hand, so a schema that is wrong is a bug in the app.

## Generating the schema

```bash
uv run python manage.py spectacular --file schema.yml --validate --fail-on-warn
```

`--fail-on-warn` must pass. Warnings mean drf-spectacular guessed a type, which shows up in `map/`
as `any` or a wrong type. Live versions: `/api/schema/` (YAML/JSON) and `/api/docs/` (Swagger UI).

## Keeping it accurate

- Serializers describe responses. For anything not backed by a serializer (function views, custom
  actions, non-model responses) add `@extend_schema(request=..., responses=...)`; use
  `inline_serializer` for small one-off shapes.
- Give every `SerializerMethodField` a return type with `@extend_schema_field`.
- Document query parameters with `OpenApiParameter`.
- Component names come from serializer class names (`MissionSerializer` → `Mission`). Keep them
  unique and stable; renaming one renames the type in `map/`.
- `COMPONENT_SPLIT_REQUEST = True` is on, so write-only and read-only fields produce separate
  request (`MissionRequest`) and response (`Mission`) types. Mark fields correctly.
- Nullable vs optional matter to TypeScript: `allow_null=True` makes `T | null`, `required=False`
  makes the key optional. Set them deliberately.

## Changing the contract

- Additive changes (new endpoint, new optional field) are safe.
- Breaking changes (removing or renaming a field, changing a type, making a field required) break
  app builds already in users' hands, since mobile updates roll out slowly. Add the new shape
  alongside the old one, migrate the app, and remove the old shape only once no supported app
  version uses it, or introduce `/api/v2/` for the resource.
- A change spanning both repos lands as one commit per repo, **backend first**, then the `map/`
  commit that regenerates the types.
- Add a test that the schema still generates (see `core/tests/test_health.py`).
