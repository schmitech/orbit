# File Adapter System Guide

## Overview

The File Adapter System enables uploading, processing, and querying various file formats through ORBIT's retrieval infrastructure. It supports multiple file types including PDF, DOCX, CSV, TXT, HTML, Markdown, JSON, images, audio, and more using both lightweight and advanced document understanding libraries.

## Features

- **Multi-format Support**: PDF, DOCX, PPTX, XLSX, TXT, CSV, JSON, HTML, Markdown, images (PNG, JPEG, TIFF), audio (WAV, MP3), and WebVTT
- **Intelligent Chunking**: Fixed-size and semantic chunking strategies
- **Advanced Document Understanding**: IBM Docling for layout-aware parsing, table extraction, OCR, and ASR
- **Dual-Path Processing**:
  - Vector stores for unstructured documents (PDF, DOCX, TXT, HTML, images with OCR)
  - DuckDB for structured data (CSV, Parquet) with SQL-like queries
- **Semantic Search**: Natural language queries over file content
- **Pluggable Storage Backends**: Local filesystem (default), AWS S3 / S3-compatible (MinIO, SeaweedFS), Azure Blob Storage, and Google Cloud Storage

## Architecture

### Storage Layer

Files are stored in an organized directory structure:
```
uploads/
  {api_key}/
    {file_id}/
      {filename}                    # Actual file
      {filename}.metadata.json     # Metadata sidecar
```

### Processing Pipeline

1. **Upload**: File uploaded via API
2. **Validation**: File type and size validation
3. **Storage**: File saved to storage backend
4. **Extraction**: Text and metadata extracted using format-specific processors
   - **Basic processors**: pypdf, python-docx, pandas for common formats
   - **Advanced processor**: IBM Docling for complex documents, images, and audio
5. **Chunking**: Content chunked using configured strategy
6. **Indexing**: Chunks indexed in vector store or DuckDB
7. **Metadata**: Processing status tracked in SQLite

### Dual-Path Strategy

#### Path 1: Vector Store (Unstructured Documents)
- Files: PDF, DOCX, TXT, HTML, MD, images, audio
- Processing: Text extraction → Chunking → Embedding → Vector store
- Query: Semantic search over chunks
- Use case: Document Q&A

#### Path 2: DuckDB (Structured Data)  
- Files: CSV, Parquet
- Processing: Load into DuckDB table
- Query: SQL-like queries via intent templates
- Use case: Data exploration and analysis

## Supported Libraries

### Basic Processors (Fast & Lightweight)
- **pypdf 6.0.0+**: PDF text extraction
- **python-docx**: Microsoft Word documents
- **python-pptx**: PowerPoint presentations (slides, tables, text shapes)
- **openpyxl**: Excel spreadsheets (multi-sheet, formulas as values)
- **webvtt-py**: WebVTT subtitles/captions with timestamps
- **pandas**: CSV and structured data
- **BeautifulSoup**: HTML parsing
- Standard library: Plain text, JSON

### Advanced Processor (IBM Docling)
- **Document formats**: PDF, DOCX, PPTX, XLSX, HTML
- **Layout understanding**: Page structure, reading order, tables
- **Specialized features**:
  - OCR for scanned documents and images
  - ASR (Automatic Speech Recognition) for audio
  - Advanced table extraction
  - Formula and code detection
- **Additional formats**: Images (PNG, JPEG, TIFF), audio (WAV, MP3), WebVTT

**Important Security Note**: Docling uses lazy initialization to prevent outbound connections to HuggingFace at server startup. The `DocumentConverter` is only initialized when actually processing a file that requires it, not during server startup. This addresses security concerns about outbound connections.

**Configuration**: Docling can be enabled/disabled via `files.processing.docling_enabled` in `config.yaml`. When disabled, the system automatically falls back to format-specific processors (pypdf, python-docx, etc.) for supported formats. See [Processor Selection Strategy](#processor-selection-strategy) below for details.

## API Endpoints

### Upload File

```bash
curl -X POST "http://localhost:3000/api/files/upload" \
  -H "X-API-Key: your-api-key" \
  -F "file=@document.pdf"
```

Response:
```json
{
  "file_id": "uuid",
  "filename": "document.pdf",
  "mime_type": "application/pdf",
  "file_size": 123456,
  "status": "completed",
  "chunk_count": 15,
  "message": "File uploaded and processed successfully"
}
```

### List Files

```bash
curl -X GET "http://localhost:3000/api/files" \
  -H "X-API-Key: your-api-key"
```

Response:
```json
[
  {
    "file_id": "uuid",
    "filename": "document.pdf",
    "mime_type": "application/pdf",
    "file_size": 123456,
    "upload_timestamp": "2024-01-01T00:00:00",
    "processing_status": "completed",
    "chunk_count": 15,
    "storage_type": "vector"
  }
]
```

### Get File Info

```bash
curl -X GET "http://localhost:3000/api/files/{file_id}" \
  -H "X-API-Key: your-api-key"
```

### Query File

```bash
curl -X POST "http://localhost:3000/api/files/{file_id}/query" \
  -H "X-API-Key: your-api-key" \
  -H "Content-Type: application/json" \
  -d '{"query": "What is this document about?", "max_results": 5}'
```

Response:
```json
{
  "file_id": "uuid",
  "filename": "document.pdf",
  "results": [
    {
      "content": "chunk text...",
      "metadata": {
        "chunk_id": "...",
        "file_id": "uuid",
        "chunk_index": 0,
        "page_number": 2,
        "confidence": 0.95
      }
    }
  ]
}
```

When Docling extracts a table from a vector-backed file, the query result's `content` is a Markdown table rendered from the stored cells (for example, `| Name | Age |\n| --- | --- |\n| Alice | 30 |\n`). The complete cell grid is available at `results[].file_metadata.chunk_metadata.cells`; it is not copied into vector-store metadata. Rendering also works for encrypted files after their chunk metadata is decrypted. If a table exceeds the embedding budget and is split, each result keeps its indexed text until Phase 3 adds row-aware splitting. Page citations appear as `metadata.page_number` or `metadata.page_range_start`/`metadata.page_range_end` when Docling reports provenance; page fields are absent when unknown. CSV and Parquet files on the DuckDB path retain their existing structured-query behavior.

### Delete File

```bash
curl -X DELETE "http://localhost:3000/api/files/{file_id}" \
  -H "X-API-Key: your-api-key"
```

Response:
```json
{
  "message": "File deleted successfully",
  "file_id": "uuid"
}
```

### Delete All Files

Delete all files for an API key:

```bash
curl -X DELETE "http://localhost:3000/api/files" \
  -H "X-API-Key: your-api-key"
```

Response:
```json
{
  "message": "Deleted 5 file(s)",
  "deleted_count": 5,
  "errors": null
}
```

This endpoint deletes all files, chunks, and vector store entries for the specified API key. Useful for cleanup and testing.

## Configuration

Configure the file adapter in `config/adapters.yaml`:

```yaml
- name: "file-document-qa"
  enabled: true
  type: "retriever"
  datasource: "file"
  adapter: "file"
  
  config:
    # Storage (the active backend is selected globally via files.storage_backend
    # in config.yaml — see "Storage Backends" below. storage_root applies to the
    # filesystem backend.)
    storage_root: "./uploads"
    max_file_size: 52428800  # 50MB
    
    # Chunking
    chunking_strategy: "semantic"  # or "fixed"
    chunk_size: 10  # sentences for semantic, characters for fixed
    chunk_overlap: 2
    
    # Vector store
    vector_store: "chroma"
    collection_prefix: "files_"
    
    # Supported types
    supported_types:
      - "application/pdf"
      - "text/plain"
      - "text/markdown"
      - "text/csv"
      - "application/json"
      - "text/html"
      - "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
      - "application/vnd.openxmlformats-officedocument.presentationml.presentation"
      - "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
      - "image/png"
      - "image/jpeg"
      - "image/tiff"
      - "audio/wav"
      - "audio/mpeg"
      - "text/vtt"
      
    # Q&A
    confidence_threshold: 0.3
    max_results: 5
    return_results: 3
    
    # DuckDB
    enable_duckdb_path: true
    duckdb_store: "duckdb"
    
    # Docling processor configuration (in config/config.yaml)
    # files:
    #   processing:
    #     docling_enabled: true  # Enable/disable docling (default: true)
```

## Supported File Types

| Type | MIME Type | Processor (when docling enabled) | Processor (when docling disabled) | Path | Notes |
|------|-----------|----------------------------------|-------------------------------------|------|-------|
| PDF | `application/pdf` | docling | PDFProcessor (pypdf) | Vector | Layout-aware parsing with Docling; basic text extraction with pypdf |
| DOCX | `application/...docx` | docling | DOCXProcessor (python-docx) | Vector | Structure preservation |
| PPTX | `application/...pptx` | docling | PPTXProcessor (python-pptx) | Vector | Slide and table extraction |
| XLSX | `application/...xlsx` | docling | XLSXProcessor (openpyxl) | Vector | Multi-sheet support with row/column extraction |
| TXT | `text/plain` | TextProcessor | TextProcessor | Vector | Plain text (same for both) |
| Markdown | `text/markdown` | TextProcessor | TextProcessor | Vector | Plain text (same for both) |
| CSV | `text/csv` | docling | CSVProcessor (pandas) | DuckDB/Vector | Dual-path support |
| JSON | `application/json` | JSONProcessor | JSONProcessor | Vector | Structured data (same for both) |
| HTML | `text/html` | docling | HTMLProcessor (BeautifulSoup) | Vector | Advanced parsing with Docling; basic parsing with BeautifulSoup |
| PNG/JPEG/TIFF | `image/*` | Vision Services | Vision Services | Vector | Uses configured vision provider (not docling) |
| WAV/MP3 | `audio/*` | Audio Services | Audio Services | Vector | Uses configured audio provider (not docling) |
| VTT | `text/vtt` | docling | VTTProcessor (webvtt-py) | Vector | Subtitle/caption extraction with timestamps |

**Key Points:**
- When `docling_enabled: true` (default): Docling is used for PDF, DOCX, PPTX, XLSX, HTML, CSV, VTT
- When `docling_enabled: false`: Format-specific processors are used automatically (PDFProcessor, DOCXProcessor, PPTXProcessor, XLSXProcessor, VTTProcessor, etc.)
- Images and audio are handled by Vision/Audio Services, not docling processors
- All formats now have fallback processors - no docling dependency required

## Processor Selection Strategy

The system intelligently selects the best processor for each file based on registration order and availability:

### When Docling is Enabled (Default)

1. **Docling processor** is registered first and takes precedence for formats it supports
   - Provides advanced features: layout understanding, OCR, ASR, table extraction
   - Uses lazy initialization - no outbound connections until actually processing a file
   - Supports: PDF, DOCX, PPTX, XLSX, HTML, images, audio, VTT

2. **Format-specific processors** are registered as alternatives
   - Available but only used if docling is disabled or unavailable
   - Examples: PDFProcessor (pypdf), DOCXProcessor (python-docx), CSVProcessor (pandas)

### When Docling is Disabled

The system automatically falls back to format-specific processors:

- **PDF** → `PDFProcessor` (pypdf) - no network calls
- **DOCX** → `DOCXProcessor` (python-docx) - no network calls
- **PPTX** → `PPTXProcessor` (python-pptx) - no network calls
- **XLSX** → `XLSXProcessor` (openpyxl) - no network calls
- **VTT** → `VTTProcessor` (webvtt-py) - no network calls
- **CSV** → `CSVProcessor` (pandas) - no network calls
- **HTML** → `HTMLProcessor` (beautifulsoup4) - no network calls
- **JSON** → `JSONProcessor` (standard library) - no network calls
- **Text/Code files** → `TextProcessor` (standard library) - no network calls
- **Images** → Vision Services (configured provider) - may use local or cloud models
- **Audio** → Audio Services (configured provider) - may use local or cloud models

All document formats now have local fallback processors with no network dependencies.

### Configuration

Control docling behavior in `config/config.yaml`:

```yaml
files:
  processing:
    # Enable/disable docling processor
    # When disabled, automatically uses format-specific processors (pypdf, python-docx, etc.)
    # Default: true (enabled with lazy initialization - no startup connections)
    docling_enabled: true
```

**Recommendation**: Keep `docling_enabled: true` (default) to:
- Prevent outbound connections at startup (lazy initialization)
- Support all formats including PPTX/XLSX/VTT
- Only connect to HuggingFace when actually processing files that need it

**Security-conscious environments**: Set `docling_enabled: false` if you:
- Want to completely prevent any HuggingFace connections
- Prefer using lightweight format-specific processors only
- All formats (including PPTX, XLSX, VTT) are fully supported without docling

## Chunking Strategies

### Fixed-Size Chunking

- Splits text into fixed-size chunks with overlap
- Fast and simple
- May split sentences

Configuration:
```yaml
chunking_strategy: "fixed"
chunk_size: 1000
chunk_overlap: 200
```

### Semantic Chunking

- Sentence-boundary aware
- Better coherence
- Uses sentence-transformers (if available)

Configuration:
```yaml
chunking_strategy: "semantic"
chunk_size: 10  # sentences
chunk_overlap: 2
```

### Table-Aware Chunking

- Detects markdown table blocks and keeps each table as its own chunk, never splitting a row
- Oversized tables are split by row group (header/separator repeated in each piece) instead of mid-row
- Surrounding prose falls back to standard recursive (paragraph/sentence/word) chunking

Configuration:
```yaml
chunking_strategy: "table_aware"
chunk_size: 1000
```

## Query Examples

### Querying a PDF Document

```bash
curl -X POST "http://localhost:3000/api/files/{file_id}/query" \
  -H "X-API-Key: key" \
  -H "Content-Type: application/json" \
  -d '{"query": "What are the main conclusions in this document?"}'
```

### Querying CSV Data

CSV files are loaded into DuckDB for SQL-like querying:

```bash
curl -X POST "http://localhost:3000/api/files/{csv_file_id}/query" \
  -H "X-API-Key: key" \
  -d '{"query": "What are the total sales by region?"}'
```

This translates to intent-based SQL queries using templates.

### Querying Images with Text

Images are processed with OCR:

```bash
curl -X POST "http://localhost:3000/api/files/{image_id}/query" \
  -H "X-API-Key: key" \
  -d '{"query": "What text is visible in this image?"}'
```

### Querying Audio Files

Audio files use ASR for transcription:

```bash
curl -X POST "http://localhost:3000/api/files/{audio_id}/query" \
  -H "X-API-Key: key" \
  -d '{"query": "What was discussed in this recording?"}'
```

## Integration with Chat

Files can be referenced in chat queries:

```
"What does contract.pdf say about payment terms?"
"What are the trends in sales_data.csv?"
"What text is in image.png?"
"What was discussed in meeting_audio.wav?"
```

The system resolves file references and queries appropriate collections.

## Storage Backends

Uploaded files (and generated media) are stored through a pluggable storage
backend. The backend is selected globally by `files.storage_backend` in
`config/config.yaml`:

| Backend        | `storage_backend` value | Backing store                          |
|----------------|-------------------------|----------------------------------------|
| Filesystem     | `filesystem` (default)  | Local directory (`storage_root`)       |
| AWS S3         | `s3`                    | An S3 bucket                           |
| S3-compatible  | `minio`                 | MinIO / SeaweedFS / any S3-compatible store |
| Azure Blob     | `azure`                 | An Azure Blob container                |
| Google Cloud   | `gcs`                   | A Google Cloud Storage bucket          |

All backends share the same object layout — the file plus a JSON metadata
sidecar (`{filename}.metadata.json`) under `{api_key}/{file_id}/`. Switching
backends requires no application or adapter changes; the file metadata index
(`uploaded_files`/`file_chunks`) remains in the main backend database regardless
of where the file bytes live.

> **Note:** The backend is chosen globally. The `storage_backend` key that
> appears in individual adapter configs is documentation-only — all adapters use
> the backend configured under `files:` in `config.yaml`.

### Cloud dependencies

The S3, Azure, and GCS backends require the `cloud-services` dependency profile:

```bash
./install/setup.sh --profile cloud-services
```

This installs `boto3` (S3/MinIO), `azure-storage-blob` + `azure-identity`
(Azure), and `google-cloud-storage` (GCS). The default filesystem backend needs
no extra dependencies. Cloud SDKs are imported lazily, so they are only required
when a cloud backend is actually selected.

> The bucket / container must **already exist** — ORBIT does not create it. The
> backend verifies access at startup and fails loudly if the bucket/container is
> missing or credentials are invalid.

### Filesystem (default)

```yaml
files:
  storage_backend: "filesystem"
  storage_root: "./uploads"   # root directory for uploaded files
```

### AWS S3 / S3-compatible (MinIO)

```yaml
files:
  storage_backend: "s3"        # use "minio" for MinIO / S3-compatible stores
  s3:
    bucket: "${ORBIT_S3_BUCKET}"
    prefix: "${ORBIT_S3_PREFIX:-}"              # optional key prefix within the bucket
    region: "${AWS_REGION:-us-east-1}"
    endpoint_url: "${ORBIT_S3_ENDPOINT_URL:-}"  # set for MinIO / S3-compatible stores
    # Omit credentials to use the boto3 default chain (env vars / instance role / SSO):
    # access_key_id: "${AWS_ACCESS_KEY_ID:-}"
    # secret_access_key: "${AWS_SECRET_ACCESS_KEY:-}"
```

- Setting `storage_backend: "minio"` (or providing an `endpoint_url`) enables
  path-style addressing, which most MinIO deployments require.
- Credentials are optional in config — when omitted, boto3 resolves them from the
  standard chain (environment variables, EC2/ECS instance role, SSO, etc.).

### Azure Blob

```yaml
files:
  storage_backend: "azure"
  azure:
    container: "${ORBIT_AZURE_CONTAINER}"
    prefix: "${ORBIT_AZURE_PREFIX:-}"           # optional blob-name prefix
    connection_string: "${AZURE_STORAGE_CONNECTION_STRING:-}"
    # Or identity-based auth (managed identity / Entra) instead of a connection string:
    # account_url: "${AZURE_STORAGE_ACCOUNT_URL:-}"
    # account_key: "${AZURE_STORAGE_ACCOUNT_KEY:-}"  # omit to use DefaultAzureCredential
```

Authentication precedence: `connection_string` → `account_url` + `account_key`
→ `account_url` + `DefaultAzureCredential` (managed identity / Entra).

### Google Cloud Storage

```yaml
files:
  storage_backend: "gcs"
  gcs:
    bucket: "${ORBIT_GCS_BUCKET}"
    prefix: "${ORBIT_GCS_PREFIX:-}"             # optional object-name prefix
    project: "${GOOGLE_CLOUD_PROJECT:-}"        # optional; inferred from credentials if omitted
    # Omit credentials_path to use Application Default Credentials (ADC):
    # credentials_path: "${GOOGLE_APPLICATION_CREDENTIALS:-}"  # service-account JSON key file
```

Authentication precedence: `credentials_path` (service-account JSON) →
Application Default Credentials (ADC) — `GOOGLE_APPLICATION_CREDENTIALS`, `gcloud`
user credentials, or Workload Identity / the metadata server on GCP. The
service account needs object read/write plus `storage.buckets.get` on the bucket
(the startup access check calls `get_bucket`).

### Environment variables

All cloud settings use `${VAR}` interpolation, so secrets live in the environment
(or `.env`), never in the YAML. See `env.example` for the full list. Typical S3
setup:

```bash
export ORBIT_S3_BUCKET=my-orbit-uploads
export AWS_REGION=us-east-1
export AWS_ACCESS_KEY_ID=...        # or rely on an instance role
export AWS_SECRET_ACCESS_KEY=...
```

Typical Azure setup:

```bash
export ORBIT_AZURE_CONTAINER=orbit-uploads
export AZURE_STORAGE_CONNECTION_STRING="DefaultEndpointsProtocol=https;AccountName=...;AccountKey=...;EndpointSuffix=core.windows.net"
```

Typical GCS setup:

```bash
export ORBIT_GCS_BUCKET=my-orbit-uploads
export GOOGLE_CLOUD_PROJECT=my-gcp-project
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account.json  # or rely on Workload Identity / gcloud
```

### Encryption at rest

For sensitive or classified content, file bytes and the storage backend's
metadata sidecar can be encrypted at rest with AES-256-GCM, independent of
which storage backend (filesystem/S3/Azure/GCS) is selected. This is opt-in
per adapter, not global — only adapters that need it pay the cost.

1. Generate a 32-byte key and set it as an env var:
   ```bash
   python -c "import secrets, base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
   export ORBIT_FILE_ENCRYPTION_KEY=<generated-key>
   ```
2. Enable encryption globally in `config/config.yaml`:
   ```yaml
   files:
     encryption:
       enabled: true
   ```
3. Mark the adapters that require encrypted storage in `config/adapters.yaml`:
   ```yaml
   capabilities:
     requires_encryption: true
   ```

Uploads through a `requires_encryption: true` adapter are encrypted before
they reach the storage backend; other adapters are unaffected and continue to
store plaintext. Reads (`GET /api/files/{id}/content`, reprocessing) decrypt
transparently based on how the file was originally stored, so changing an
adapter's `requires_encryption` setting later does not break reads of
previously-uploaded files.

If `capabilities.requires_encryption: true` is set but `files.encryption.enabled`
is `false` (or the key is missing/invalid), uploads through that adapter fail
loudly rather than silently falling back to plaintext.

**What's covered:** the same `requires_encryption` flag also covers the RAG
pipeline, not just raw storage — indexed chunk *text* in the vector store,
and extracted content (OCR/vision descriptions, audio transcriptions) that
gets duplicated into each chunk's metadata, are both encrypted at rest too.
Embeddings are always computed from the original plaintext before encryption,
so semantic search is unaffected; only the stored document/content text and
the DB's `file_chunks.chunk_metadata` column become ciphertext. Retrieval
decrypts both transparently — the LLM still sees plaintext context.

> **Scope:** the one remaining plaintext-at-rest surface is
> `uploaded_files.metadata_json` (per-file upload bookkeeping and processing
> errors) — this field never actually holds extracted content in the first
> place (it's stored per-chunk, not per-file), so there's nothing further to
> encrypt there.

## Metadata Store

File metadata is stored in the main backend database (SQLite `orbit.db` or MongoDB, configured via `internal_services.backend` in `config.yaml`):

- `uploaded_files`: File metadata and processing status
- `file_chunks`: Chunk references and vector store mappings

This enables:
- File tracking and lifecycle management
- Chunk cleanup on file deletion
- Multi-tenancy via API key isolation
- Processing status monitoring
- Unified database backend (no separate `files.db`)

## Installation Notes

### NumPy Compatibility

The system uses NumPy 1.x (`numpy<2.0`) for compatibility with PyTorch and transformers. This is configured in `install/dependencies.toml`:

```toml
"numpy<2.0.0",  # Pin to NumPy 1.x for compatibility
```

This prevents the NumPy 2.x compatibility issues that can cause server startup failures.

## Best Practices

### File Size
- Keep files under 50MB for optimal performance
- Larger files may take longer to process

### Chunk Size
- 1000 characters for fixed chunking
- 10 sentences for semantic chunking
- Adjust based on document structure

### Collection Naming
- Use `collection_prefix` to organize file collections
- Format: `{prefix}{api_key}_{timestamp}`

### Storage
- Use the filesystem backend for development; monitor disk usage with large volumes
- Use S3, MinIO, Azure Blob, or GCS in production for durability and horizontal scaling
- Prefer instance roles / managed identity over static keys where possible
- The bucket/container must exist before starting the server (ORBIT does not create it)

## Troubleshooting

### File Processing Fails
- Check file format is supported
- Verify file size is within limits
- Check logs for processor errors
- Check that required libraries are installed (python-pptx, openpyxl, webvtt-py for their respective formats)

### No Results from Query
- Ensure file processing completed
- Verify chunks were indexed
- Check confidence threshold

### Storage Issues
- Monitor disk space
- Check storage backend configuration
- Verify write permissions

### Server Startup Issues
- Ensure NumPy version is compatible (should be < 2.0)
- Check virtual environment is activated
- Verify all dependencies installed correctly

### Outbound Connection Concerns (Security)
- **By default**: Docling uses lazy initialization - no connections at startup
- **To completely disable**: Set `files.processing.docling_enabled: false` in `config.yaml`
- **When disabled**: System automatically uses format-specific processors (pypdf, python-docx, python-pptx, openpyxl, webvtt-py, etc.)
- All formats are fully supported without docling - no functionality loss

## Security Considerations

### Outbound Connections

The system is designed to minimize outbound connections:

1. **Docling Lazy Initialization**: 
   - Docling's `DocumentConverter` is only created when actually processing a file
   - No connections to HuggingFace at server startup
   - Connections only occur when processing files that require docling

2. **Format-Specific Processors**:
   - All format-specific processors (pypdf, python-docx, pandas, etc.) are local libraries
   - No network calls required
   - Available when docling is disabled

3. **Vision/Audio Services**:
   - Use configured providers (may be local or cloud-based)
   - Configured separately from file processors
   - Can use local models to avoid outbound connections

### Recommended Configuration for Security-Conscious Environments

```yaml
files:
  processing:
    docling_enabled: false  # Disable docling to prevent any HuggingFace connections
```

**Trade-offs**:
- ✅ No outbound connections to HuggingFace
- ✅ Uses lightweight local processors
- ✅ All formats supported (PPTX, XLSX, VTT via python-pptx, openpyxl, webvtt-py)
- ⚠️ Docling provides more advanced features (OCR, layout understanding) for complex documents

### Encryption at Rest

For sensitive/classified content, see [Storage Backends → Encryption at rest](#encryption-at-rest)
above — per-adapter opt-in encryption (AES-256-GCM) covering file bytes, the
storage metadata sidecar, indexed vector-store chunk text, and chunk-level
extracted content.

## Future Enhancements

- [x] Cloud storage backends (AWS S3, MinIO, Azure Blob, Google Cloud Storage)
- [x] Per-adapter file encryption at rest (file bytes + metadata sidecar)
- [x] Encrypt vector-store chunk text and chunk-level extracted content
- [ ] Cloud KMS / envelope encryption and key rotation — see [File Encryption Roadmap](file-encryption-roadmap.md)
- [x] Advanced chunking (structure-aware, table-aware) — `TableAwareChunker` detects table boundaries and row-splits oversized tables; available via `chunking_strategy: "table_aware"` — see [Document Understanding Enhancements](../roadmap/complete/document-understanding-enhancements.md)
- [ ] Multi-document analysis
- [ ] Streaming processing for large files
- [ ] Document versioning and history
- [x] Table extraction from PDFs, structured cell persistence, and query-time Markdown rendering — see [Document Understanding Enhancements](../roadmap/complete/document-understanding-enhancements.md)
- [x] Citation and source tracking — see [Document Understanding Enhancements](../roadmap/complete/document-understanding-enhancements.md)
- [ ] Chart understanding (bar charts, line plots, etc.)
- [ ] Chemistry structure understanding

## See Also

- [Adapter Configuration](adapter-configuration.md)
- [Vector Store Architecture](../vector-stores/vector_store_architecture.md)
- [Retriever Architecture](../../server/retrievers/README.md)
