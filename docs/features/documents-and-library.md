# Documents and Library

**What this covers:** the document editor, version history, PDF import/export and form tools, the Library modal, and personal-document retrieval (RAG).
**Who it is for:** users working with documents and developers changing document or Library code.

## Document editor

Documents are living text/code/Markdown/HTML/CSV files with version history. They are stored in the `documents` and `document_versions` tables. A document can belong to a chat session or live independently in the Library.

The editor is implemented in `static/js/document.js`; the Library modal is in `static/js/documentLibrary.js`. The agent can create, edit, update, or suggest changes to documents through `create_document`, `edit_document`, `update_document`, `suggest_document`, and `manage_documents`.

### Document endpoints

| Endpoint | Purpose |
| --- | --- |
| `POST /api/document` | Create a document. |
| `POST /api/documents/import-pdf` | Upload a PDF and create a document (form-backed or plain PDF wrapper). |
| `GET /api/documents/library` | List documents with search, language filter, sort, pagination, and archived view. |
| `GET /api/documents/{session_id}` | List documents for a session. |
| `GET /api/document/{doc_id}` | Read a document. |
| `POST /api/document/{doc_id}/archive` | Archive a document. |
| `POST /api/document/{doc_id}/extract-pdf-text` | Extract PDF text. |
| `POST /api/documents/export-zip` | Export documents as a zip. |
| `PUT /api/document/{doc_id}` | Update content (creates a version). |
| `PATCH /api/document/{doc_id}` | Update title, language, or session. |
| `DELETE /api/document/{doc_id}` | Delete a document. |
| `GET /api/document/{doc_id}/versions` | List versions. |
| `GET /api/document/{doc_id}/version/{num}` | Read a version. |
| `POST /api/document/{doc_id}/restore/{num}` | Restore a version. |
| `POST /api/documents/tidy` | Tidy documents. |
| `POST /api/documents/ai-tidy` | AI-assisted tidy. |
| `POST /api/document/{doc_id}/export-pdf/preview` | Preview PDF export. |
| `GET /api/document/{doc_id}/render-pages` | Render PDF pages. |
| `GET /api/document/{doc_id}/page/{page_no}.png` | Render one PDF page as PNG. |
| `POST /api/document/{doc_id}/ai-fill-annotations` | AI-fill PDF annotations/forms. |
| `GET /api/document/{doc_id}/render-pdf` | Render the PDF viewer. |
| `GET /api/document/{doc_id}/export-pdf` | Export as PDF. |

Document creation requires `can_use_documents`. Owner checks apply to documents and their sessions.

### PDF tools

PDF import detects AcroForm fields. If fields exist, Zephyrus creates a form-backed Markdown document with clickable inputs; otherwise it creates a plain PDF document with a `pdf_source` marker so the viewer renders pages without overlays. PDF page rendering and form-filling require the optional `PyMuPDF` dependency (AGPL-3.0). Text extraction uses `pypdf` in the core install.

## Library

The Library modal (`static/js/documentLibrary.js`) has four tabs:

- **Chats** - browse and manage chat sessions.
- **Documents** - browse documents with search, language facets, sorting, archived view, and chunked reveal.
- **Research** - saved Deep Research reports.
- **Archive** - archived items.

The Library is opened from the rail button or the `/library` route. It uses `/api/documents/library`, `/api/sessions`, `/api/sessions/archived`, and `/api/research/library`.

## Personal documents and RAG

Personal documents are files or directories indexed for retrieval in chat. The manager lives in `src/personal_docs.py`; RAG lives in `src/rag_manager.py`, `src/rag_vector.py`, and `src/chroma_client.py`.

### Personal-docs endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/personal` | List personal-doc sources. |
| `POST /api/personal/reload` | Reload the personal-docs index. |
| `POST /api/personal/add_directory` | Add a directory to the index. |
| `DELETE /api/personal/remove_directory` | Remove a directory. |
| `POST /api/personal/upload` | Upload a personal document. |
| `DELETE /api/personal/file` | Remove a file. |

Uploads are stored per owner under `data/personal_uploads/<owner>/`; indexed content and vectors live under `data/rag/` and `data/chroma/`. The `rag` feature flag and the chat RAG toggle control retrieval. RAG requires the `can_use_documents` privilege for document actions.

### Embeddings

Embeddings can use an OpenAI-compatible HTTP endpoint (`EMBEDDING_URL`, `EMBEDDING_MODEL`, `EMBEDDING_API_KEY`) or local FastEmbed (`FASTEMBED_MODEL`, default `sentence-transformers/all-MiniLM-L6-v2`). Embedding model management is under `/api/embeddings/*` (admin-only): list models, download/status/delete a model, and get/set/delete a custom endpoint. The cache lives under `data/fastembed_cache/` or `FASTEMBED_CACHE_PATH`.

## Related pages

- [Gallery and editor](gallery-and-editor.md)
- [Deep Research](deep-research.md)
- [Memory and skills](memory-and-skills.md)
- [Data reference](../api/data-reference.md)
- [Endpoint reference](../api/endpoints.md)
