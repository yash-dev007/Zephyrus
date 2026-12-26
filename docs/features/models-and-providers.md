# Models and providers

**What this covers:** model endpoints, provider discovery and probing, model fallbacks, embeddings, vision/image models, and provider authentication.
**Who it is for:** users configuring models and developers changing model/provider code.

## Model endpoints

A model endpoint is a saved OpenAI-compatible base URL with an optional API key, enabled flag, model type (`llm` or `image`), cached/hidden/pinned models, and optional provider auth link. Endpoints are stored in the `model_endpoints` table; API keys are encrypted at rest.

Endpoints are owner-scoped: users see their own rows plus legacy null-owner shared rows. Non-admin users must use registered endpoints for session changes; raw endpoint URLs are admin-only.

### Endpoint routes

| Endpoint | Purpose |
| --- | --- |
| `GET /api/models` | List visible models. |
| `GET /api/model-endpoints` | List endpoints. |
| `POST /api/model-endpoints` | Create an endpoint. |
| `POST /api/model-endpoints/test` | Test an endpoint. |
| `GET /api/model-endpoints/{ep_id}/probe` | Probe an endpoint (SSE). |
| `GET /api/model-endpoints/{ep_id}/models` | List endpoint models. |
| `PATCH /api/model-endpoints/{ep_id}/models` | Update hidden/pinned models. |
| `GET /api/model-endpoints/{ep_id}/dependents` | Show settings/fallbacks using the endpoint. |
| `PATCH /api/model-endpoints/{ep_id}` | Update an endpoint. |
| `DELETE /api/model-endpoints/{ep_id}` | Delete an endpoint (clears references). |
| `GET /api/model-endpoints/probe-local` | Probe local model ports. |
| `GET /api/ping` | Ping configured hosts. |
| `GET /api/probe` | Probe models. |
| `GET /api/providers` | Provider metadata. |
| `GET /api/discover` | Discover local endpoints. |
| `GET /api/default-chat` | Default chat configuration. |
| `GET/POST /api/tools` | List or update tool enablement. |

### Model roles

Settings define separate model roles:

- **Default model** - chat and agent default.
- **Utility model** - summarization, naming, tidy actions.
- **Research model** - Deep Research.
- **Task model** - background tasks.
- **Teacher model** - optional escalation for difficult tasks.
- **Vision model** - image analysis, OCR, tagging.
- **Image model** - image generation.

Each role can have a fallback chain (`default_model_fallbacks`, `utility_model_fallbacks`, `vision_model_fallbacks`). If the primary model fails before producing output, chat dispatch retries the next entry. `share_defaults_with_users` controls whether non-admin users inherit global defaults.

### Provider authentication

Provider auth sessions are stored in `provider_auth_sessions` with encrypted access/refresh tokens. Device-flow routes support provider setup flows: `/api/copilot/device/start|poll|cancel` and `/api/chatgpt-subscription/device/start|poll|cancel`. Copilot and ChatGPT subscription routes are under `/api/copilot/*` and `/api/chatgpt-subscription/*` (see [Endpoint reference](../api/endpoints.md)). Provider-specific helpers live in `src/copilot.py`, `src/chatgpt_subscription.py`, and `src/llm_core.py`.

## Embeddings

Embeddings can use an OpenAI-compatible endpoint or local FastEmbed. See [Documents and Library](documents-and-library.md#embeddings) and the `/api/embeddings/*` routes. The default local model is `sentence-transformers/all-MiniLM-L6-v2`; the cache lives under `data/fastembed_cache/`.

## Vision and image models

- Vision models analyze images and can tag gallery images. Configure the vision model in Settings.
- Image models generate and edit images. Configure image model endpoints with `model_type="image"` and select an image model in Settings.
- Image generation is disabled by default (`image_gen_enabled: false`).

## Related pages

- [Cookbook](cookbook.md)
- [Chat](chat.md)
- [Search and web](search-and-web.md)
- [Configuration](../operations/configuration.md)
- [Endpoint reference](../api/endpoints.md)
