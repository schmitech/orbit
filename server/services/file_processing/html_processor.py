"""
HTML Processor

Handles HTML files using BeautifulSoup.
"""

import json
import logging
from typing import Any

from .base_processor import ExtractionResult, FileProcessor
from .html_charsets import HTML_CHARSETS

logger = logging.getLogger(__name__)

try:
    from bs4 import BeautifulSoup
    from bs4.dammit import EncodingDetector
    HTML_AVAILABLE = True
except ImportError:
    HTML_AVAILABLE = False
    logger.warning("beautifulsoup4 not available. HTML processing disabled.")


class HTMLProcessor(FileProcessor):
    """
    Processor for HTML files.
    
    Supports: text/html
    Requires: beautifulsoup4
    """
    
    def _parse(self, file_data: bytes) -> "BeautifulSoup":
        """Parse already decoded text, because BeautifulSoup's own charset guess can garble a whole page."""
        return BeautifulSoup(self._decode(file_data), 'html.parser')

    def _decode(self, file_data: bytes) -> str:
        """Decode by BOM or UTF-16/32 byte pattern, else as UTF-8, else by declared charset, else as windows-1252."""
        # Works for HTML too: it only needs the first characters to be ASCII
        encoding = json.detect_encoding(file_data)
        if encoding != 'utf-8':
            return file_data.decode(encoding, errors='replace')

        try:
            return file_data.decode('utf-8')
        except UnicodeDecodeError:
            pass

        declared = EncodingDetector.find_declared_encoding(file_data, is_html=True)
        return file_data.decode(HTML_CHARSETS.get(declared, 'cp1252'), errors='replace')

    def supports_mime_type(self, mime_type: str) -> bool:
        """Check if this processor supports the MIME type."""
        return HTML_AVAILABLE and mime_type.lower() == 'text/html'
    
    async def extract_text(self, file_data: bytes, filename: str | None = None) -> str:
        """Extract text from HTML."""
        if not HTML_AVAILABLE:
            raise ImportError("beautifulsoup4 not available")

        logger.debug(f"HTMLProcessor.extract_text() called for file: {filename or 'unknown'} (using BeautifulSoup)")

        try:
            soup = self._parse(file_data)
            
            # Extract title
            title = soup.find('title')
            text_parts = []
            if title:
                text_parts.append(f"Title: {title.get_text()}")
                text_parts.append("")
            
            # Extract main content
            main_content = soup.get_text(separator=' ', strip=True)
            text_parts.append(main_content)
            
            return "\n".join(text_parts)
        
        except Exception as e:
            logger.error(f"Error processing HTML: {e}")
            raise
    
    async def extract_metadata(self, file_data: bytes, filename: str | None = None) -> dict[str, Any]:
        """Extract metadata from HTML."""
        metadata = await super().extract_metadata(file_data, filename)
        
        if not HTML_AVAILABLE:
            return metadata
        
        try:
            soup = self._parse(file_data)
            
            # Extract meta tags
            meta_tags = {}
            for meta in soup.find_all('meta'):
                name = meta.get('name') or meta.get('property')
                content = meta.get('content')
                if name and content:
                    meta_tags[name] = content
            
            # Count elements
            link_count = len(soup.find_all('a'))
            img_count = len(soup.find_all('img'))
            
            metadata.update({
                'meta_tags': meta_tags,
                'link_count': link_count,
                'image_count': img_count,
                'mime_type': 'text/html',
            })
        
        except Exception as e:  # noqa: BLE001 - BeautifulSoup parsing boundary; must degrade to base metadata rather than crash
            logger.warning(f"Error extracting HTML metadata: {e}")
        
        return metadata

    async def extract(self, file_data: bytes, filename: str | None = None) -> ExtractionResult:
        """Combine extract_text/extract_metadata into one ExtractionResult."""
        text = await self.extract_text(file_data, filename)
        metadata = await self.extract_metadata(file_data, filename)
        return ExtractionResult(text=text, metadata=metadata)
