# Gallery and editor

**What this covers:** the image gallery, albums, tags, AI tagging, image transforms, and the canvas editor with drafts.
**Who it is for:** users managing images and developers changing gallery or editor code.

## Gallery

The Gallery is a browsable library for uploaded photos and AI-generated images. Images are stored in `data/generated_images/` and indexed in the `gallery_images` table; albums are in `gallery_albums`. The gallery UI lives in `static/js/gallery.js` and `static/js/galleryEditor.js`.

### Gallery capabilities

- Upload images, replace, rename, and rotate.
- Extract EXIF metadata (camera, date taken, GPS, dimensions) on upload.
- Browse by library, album, tag, favorite, and search.
- Create, edit, and delete albums; add/remove images.
- Add user tags and AI-generated tags; batch AI tagging; clear tags; dedupe tags.
- Mark favorites.
- Download selected images as a zip.
- Run image transforms: inpaint, harmonize, sharpen, denoise, local upscale, remove background, enhance face, AI upscale, and style transfer.

### Gallery endpoints

| Endpoint | Purpose |
| --- | --- |
| `POST /api/gallery/upload` | Upload an image. |
| `POST /api/gallery/{image_id}/replace` | Replace an image. |
| `POST /api/gallery/{image_id}/rename` | Rename an image. |
| `POST /api/gallery/{image_id}/rotate` | Rotate an image. |
| `POST /api/gallery/ai-upscale` | AI upscale. |
| `POST /api/gallery/style-transfer` | Style transfer. |
| `GET /api/gallery/tags` | List tags. |
| `GET /api/gallery/library` | List gallery images. |
| `GET/POST /api/gallery/albums` | List or create albums. |
| `GET /api/gallery/stats` | Gallery statistics. |
| `POST /api/gallery/ai-tag-batch` | Batch AI tagging. |
| `GET /api/gallery/{image_id}` | Read an image record. |
| `PATCH /api/gallery/{image_id}` | Update tags, favorite, or album. |
| `POST /api/gallery/download-zip` | Download images as zip. |
| `POST /api/gallery/clear-user-tags` | Clear user tags. |
| `POST /api/gallery/clear-ai-tags` | Clear AI tags. |
| `POST /api/gallery/dedupe-tags` | Deduplicate tags. |
| `DELETE /api/gallery/{image_id}` | Delete an image. |
| `POST /api/image/inpaint` | Inpaint. |
| `POST /api/image/harmonize` | Harmonize. |
| `POST /api/image/sharpen` | Sharpen. |
| `POST /api/image/denoise` | Denoise. |
| `POST /api/image/upscale-local` | Local upscale. |
| `POST /api/image/remove-bg` | Remove background. |
| `POST /api/image/enhance-face` | Enhance face. |
| `PUT/DELETE /api/gallery/albums/{album_id}` | Update or delete an album. |
| `POST /api/gallery/albums/{album_id}/add` | Add images to an album. |
| `POST /api/gallery/albums/{album_id}/remove` | Remove images from an album. |
| `POST /api/gallery/{image_id}/favorite` | Toggle favorite. |
| `POST /api/gallery/{image_id}/ai-tag` | AI-tag one image. |

Upload limits are controlled by `ZEPHYRUS_GALLERY_UPLOAD_MAX_BYTES` (default 100 MB) and `ZEPHYRUS_GALLERY_TRANSFORM_UPLOAD_MAX_BYTES` (default 25 MB). Image endpoints are validated against configured image model endpoints; outbound result URLs are checked for SSRF.

## Canvas editor

The image editor lives under `static/js/editor/`. It provides:

- Canvas state, history, layers, and layer helpers.
- Tools: move, crop, brush/stroke, lasso, lasso mask, magic wand, flood fill, clone, transform handles/session.
- Filters and effects: blur, edge feather, adjustment popup, filter string, histogram, pixel pass.
- Selection, mask, snap, checkerboard, clipboard/drop, keyboard shortcuts, and top-bar wiring.
- AI runners: inpaint, background removal (`rembg`), model selection, and misc AI tools.

Editor drafts are persisted through `/api/editor-drafts` (list, get, create, update, delete) in the `editor_drafts` table. Drafts store name, source image, dimensions, payload, thumbnail, and active flag.

## Related pages

- [Documents and Library](documents-and-library.md)
- [Models and providers](models-and-providers.md)
- [Data reference](../api/data-reference.md)
- [Endpoint reference](../api/endpoints.md)
