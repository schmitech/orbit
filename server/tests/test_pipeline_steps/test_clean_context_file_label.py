"""
CLEAN-style (file/multimodal) context must keep the "Content extracted from [filename]"
label. Without it the LLM gets an unlabeled blob and, e.g., answers "I don't have any
audio file" for a transcribed .wav. The label survives reranking: see
test_reranker_context_formatting_parity.py.
"""

from adapters.capabilities import AdapterCapabilities, FormattingStyle
from inference.pipeline.steps._context_formatting import format_clean, format_context

TRANSCRIPT = "The stale smell of old beer lingers. It takes heat to bring out the odor."

# Shape produced by FileVectorRetriever: filename lives under file_metadata.chunk_metadata
AUDIO_DOC = {
    'content': TRANSCRIPT,
    'metadata': {'chunk_id': 'f1_chunk_0', 'file_id': 'f1', 'chunk_index': 0, 'confidence': 0.17},
    'file_metadata': {
        'file_id': 'f1',
        'chunk_index': 0,
        'chunk_metadata': {
            'filename': 'harvard.wav',
            'mime_type': 'audio/wav',
            'extraction_method': 'audio_transcription',
        },
    },
}


def test_format_clean_finds_filename_in_chunk_metadata():
    formatted = format_clean([AUDIO_DOC])
    assert "Content extracted from [harvard.wav]" in formatted
    assert TRANSCRIPT in formatted


def test_clean_format_does_not_label_non_file_rows_as_uploads():
    # e.g. cached intent-SQL rows formatted for a CLEAN-style adapter
    capabilities = AdapterCapabilities(formatting_style=FormattingStyle.CLEAN)
    rows = [{'content': 'order_id: 42, total: 19.99', 'metadata': {'source': 'orders'}}]

    formatted = format_context(rows, capabilities)

    assert "Content extracted from" not in formatted
    assert 'order_id: 42' in formatted


def test_format_clean_tolerates_undecodable_chunk_metadata():
    # get_chunk_info leaves the raw string in place when JSON decoding fails
    doc = {'content': TRANSCRIPT, 'metadata': {'file_id': 'f1'}, 'file_metadata': {'chunk_metadata': '{not json'}}

    formatted = format_clean([doc])

    assert "Content extracted from uploaded file(s)" in formatted
    assert TRANSCRIPT in formatted
