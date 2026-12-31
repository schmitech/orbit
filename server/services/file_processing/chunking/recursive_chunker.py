"""
Recursive Chunker

Recursively splits text using hierarchical rules (paragraphs → sentences → words).
Handles complex document structures better than simple chunking.
"""

import logging
import re
from bisect import bisect_left
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal

from .base_chunker import Chunk, TextChunker
from .utils import TokenizerProtocol, split_by_regex, split_sentences

logger = logging.getLogger(__name__)


@dataclass
class RecursiveLevel:
    """
    Defines a level in the recursive chunking hierarchy.
    
    Attributes:
        delimiters: List of delimiters to split on (e.g., ["\n\n"] for paragraphs)
        include_delim: Whether to include delimiter in chunk ("prev", "next", or None)
        whitespace: If True, split on whitespace instead of delimiters
        regex: If set, split on every match of this pattern instead of literal
            delimiters (e.g. markdown header lines)
    """
    delimiters: list[str] | None = None
    include_delim: Literal["prev", "next"] | None = "prev"
    whitespace: bool = False
    regex: str | None = None


class RecursiveRules:
    """
    Defines recursive chunking rules with hierarchical levels.
    
    Example:
        rules = RecursiveRules([
            RecursiveLevel(delimiters=["\n\n"], include_delim="prev"),  # Paragraphs
            RecursiveLevel(delimiters=[". ", "! ", "? "], include_delim="prev"),  # Sentences
            RecursiveLevel(whitespace=True),  # Words
        ])
    """
    
    def __init__(self, levels: list[RecursiveLevel] | None = None):
        """
        Initialize recursive rules.
        
        Args:
            levels: List of RecursiveLevel objects defining chunking hierarchy.
                If None, uses default: paragraphs → sentences → words
        """
        if levels is None:
            # Default: paragraphs → sentences → words
            levels = [
                RecursiveLevel(delimiters=["\n\n", "\n\n\n"], include_delim="prev"),
                RecursiveLevel(delimiters=[". ", "! ", "? ", "\n"], include_delim="prev"),
                RecursiveLevel(whitespace=True),
            ]
        self.levels = levels
    
    def __len__(self) -> int:
        """Return number of levels."""
        return len(self.levels)
    
    def __getitem__(self, index: int) -> RecursiveLevel:
        """Get level by index."""
        return self.levels[index]
    
    @classmethod
    def default(cls) -> "RecursiveRules":
        """Create default recursive rules."""
        return cls()


class RecursiveChunker(TextChunker):
    """
    Recursive chunking strategy.
    
    Splits text recursively using hierarchical rules:
    - First level: paragraphs (double newlines)
    - Second level: sentences (periods, exclamation marks, etc.)
    - Third level: words (whitespace)
    
    Handles complex document structures better than simple chunking.
    """
    
    def __init__(
        self,
        chunk_size: int = 2048,
        min_characters_per_chunk: int = 24,
        rules: RecursiveRules | None = None,
        tokenizer: str | TokenizerProtocol | None = None
    ):
        """
        Initialize recursive chunker.
        
        Args:
            chunk_size: Maximum chunk size (in tokens if tokenizer provided, else characters)
            min_characters_per_chunk: Minimum characters per chunk
            rules: RecursiveRules object defining chunking hierarchy.
                If None, uses default: paragraphs → sentences → words
            tokenizer: Optional tokenizer for token-aware chunking.
                If None, uses character-based chunking.
        """
        super().__init__(tokenizer=tokenizer)
        
        if chunk_size <= 0:
            raise ValueError("chunk_size must be greater than 0")
        if min_characters_per_chunk <= 0:
            raise ValueError("min_characters_per_chunk must be greater than 0")
        
        self.chunk_size = chunk_size
        self.min_characters_per_chunk = min_characters_per_chunk
        self.rules = rules if rules is not None else RecursiveRules.default()

    @classmethod
    def from_config(
        cls,
        chunk_size: int,
        overlap: int,
        tokenizer: str | TokenizerProtocol | None,
        options: dict[str, Any],
    ) -> "RecursiveChunker":
        """
        Build from the chunker-construction options _init_chunker assembles.

        `overlap` is accepted for signature uniformity with other chunkers'
        from_config, but unused here - RecursiveChunker (and its
        RecursiveSentenceChunker/MarkdownHeaderChunker/TableAwareChunker
        subclasses, which inherit this unchanged) has no overlap parameter.
        """
        return cls(
            chunk_size=chunk_size,
            min_characters_per_chunk=options.get('min_characters_per_chunk', 24),
            tokenizer=tokenizer,
        )
    
    def _split_text(self, text: str, level: RecursiveLevel) -> list[str]:
        """
        Split text using the given recursive level.

        Args:
            text: Text to split
            level: RecursiveLevel defining how to split

        Returns:
            List of text segments
        """
        if level.whitespace:
            splits, overfull = self._split_words(text, keep_whole=True)
            if any(overfull):
                # Cut words next to wide gaps if that saves whitespace
                cut_splits, cut_overfull = self._split_words(text, keep_whole=False)
                if cut_overfull < overfull:
                    return cut_splits
            return splits

        if level.regex:
            # Split on every regex match (e.g. markdown headers)
            return split_by_regex(
                text,
                pattern=level.regex,
                include_delim=level.include_delim,
                min_characters_per_segment=self.min_characters_per_chunk
            )

        if level.delimiters:
            # Use improved sentence splitting for delimiters
            return split_sentences(
                text,
                delimiters=level.delimiters,
                include_delim=level.include_delim,
                min_characters_per_sentence=self.min_characters_per_chunk
            )
        
        # Fallback: split by tokenizer if available
        try:
            tokens = self.tokenizer.encode(text)
            token_splits = [
                tokens[i:i + self.chunk_size]
                for i in range(0, len(tokens), self.chunk_size)
            ]
            return [self.tokenizer.decode(split) for split in token_splits]
        except Exception:  # noqa: BLE001 - pluggable tokenizer boundary; no fixed exception surface
            # Final fallback: character-based split
            return [text[i:i + self.chunk_size] for i in range(0, len(text), self.chunk_size)]
    
    def _split_words(self, text: str, keep_whole: bool) -> tuple[list[str], tuple[int, int]]:
        """
        Split text into words, each with the whitespace before it: BPE tokenizers
        count "word " as an extra token, " word" not. _merge_splits packs them up to
        chunk_size in whatever unit the tokenizer counts.

        A gap that does not fit in a chunk with its word is shared with the previous word.

        Args:
            text: Text to split
            keep_whole: Move as much of a gap as it takes to keep the word after it
                whole, instead of as little as possible

        Returns:
            Tuple of (splits, (number of words left with more whitespace than fits,
            total tokens over chunk_size))
        """
        # Trailing whitespace is stripped first: it makes the regex quadratic
        body = text.rstrip()
        tail = text[len(body):]
        words = re.findall(r'\s*\S+', body)
        splits = []
        overfull = excess = 0
        # Whitespace the current word must take over from the gap after it
        moved = tail if len(tail) < self.chunk_size else ''
        # Right to left, so that a word can pass on what it has no room for
        for i in range(len(words) - 1, -1, -1):
            word = words[i].lstrip()
            gap = words[i][:len(words[i]) - len(word)]
            if len(gap) >= self.chunk_size:
                # A gap that fills a whole chunk carries no content
                gap = ' '
            content = word + moved
            cut = 0
            if (len(gap) > 1 or moved) and self.count_tokens(gap + content) > self.chunk_size:
                if i > 0:
                    # A single character cannot be cut, so its gap has to move even if that
                    # overfills the previous word, which is then cut by length
                    if (keep_whole or len(word) == 1) and self.count_tokens(content) <= self.chunk_size:
                        cut = self._gap_overflow(gap, content)
                    if not cut or (
                        len(word) > 1
                        and self.count_tokens(words[i - 1].lstrip() + gap[:cut]) > self.chunk_size
                    ):
                        cut = self._gap_overflow(gap, word[0])
                # The end of the word has to fit with what it took over; a single
                # character has to fit with the rest of its gap as well
                end = gap[cut:] + content if len(word) == 1 else word[-1] + moved
                over = self.count_tokens(end) - self.chunk_size
                if over > 0:
                    overfull += 1
                    excess += over
            splits.append(gap[cut:] + content)
            moved = gap[:cut]
        splits.reverse()
        return splits, (overfull, excess)

    def _gap_overflow(self, gap: str, content: str) -> int:
        """Return how many characters to cut off the start of gap for the rest to fit with content."""
        return bisect_left(
            range(len(gap)), True,
            key=lambda cut: self.count_tokens(gap[cut:] + content) <= self.chunk_size,
        )

    def _merge_splits(self, splits: list[str], token_counts: list[int]) -> list[str]:
        """
        Merge short splits into larger chunks respecting chunk_size.

        Args:
            splits: List of text splits
            token_counts: List of token counts for each split

        Returns:
            List of merged chunks
        """
        if not splits or not token_counts:
            return []

        if len(splits) != len(token_counts):
            raise ValueError(f"Number of splits {len(splits)} does not match token counts {len(token_counts)}")

        # If all splits are larger than chunk_size, return as-is
        if all(count > self.chunk_size for count in token_counts):
            return splits

        merged = []
        current_chunk = []
        current_token_count = 0

        for split, token_count in zip(splits, token_counts):
            if current_token_count + token_count <= self.chunk_size:
                # Add to current chunk
                current_chunk.append(split)
                current_token_count += token_count
            else:
                # Finalize current chunk
                if current_chunk:
                    # Join with empty string since delimiters are already included
                    # in the splits (from include_delim="prev" in split_sentences)
                    merged.append(''.join(current_chunk))

                # Start new chunk
                current_chunk = [split]
                current_token_count = token_count

        # Add remaining chunk
        if current_chunk:
            merged.append(''.join(current_chunk))

        return merged
    
    def _recursive_chunk(
        self,
        text: str,
        level: int = 0,
        file_id: str = "",
    ) -> list[Chunk]:
        """
        Recursively chunk text.
        
        Args:
            text: Text to chunk
            level: Current recursion level
            file_id: ID of source file
            
        Returns:
            List of Chunk objects
        """
        if not text.strip():
            return []
        
        # If we've exhausted all levels, return as single chunk
        if level >= len(self.rules):
            token_count = self.count_tokens(text)
            if token_count > self.chunk_size and len(text) > 1:
                # No boundary left (CJK, minified JSON, long URLs): cut by length,
                # into equal parts so that no tiny remainder is left over
                parts = min(len(text), -(-token_count // self.chunk_size))
                cuts = [len(text) * i // parts for i in range(parts + 1)]
                # A blank first or last part would get dropped: cut inside the word instead
                start, end = len(text) - len(text.lstrip()), len(text.rstrip())
                if end - start > 1 and cuts[1] <= start:
                    cuts = [0, min(start + max(1, (self.chunk_size - start) // 2), end - 1), len(text)]
                elif end - start > 1 and cuts[-2] >= end:
                    room = self.chunk_size - (len(text) - end)
                    cuts = [0, max(end - max(1, room // 2), start + 1), len(text)]
                return [
                    chunk
                    for left, right in pairwise(cuts)
                    for chunk in self._recursive_chunk(text[left:right], level, file_id)
                ]
            return [Chunk(
                chunk_id="_pending",
                file_id=file_id,
                text=text,
                chunk_index=0,  # Will be set by caller
                metadata={
                    'level': level,
                    'token_count': token_count,
                    'strategy': 'recursive',
                }
            )]
        
        # Get current rule
        curr_rule = self.rules[level]
        
        # Split text at current level
        splits = self._split_text(text, curr_rule)
        
        if not splits:
            return []
        
        # Calculate token counts for splits
        token_counts = [self.count_tokens(split) for split in splits]
        
        # Merge splits that are too small
        merged = self._merge_splits(splits, token_counts)
        
        # Chunk long merged splits recursively
        chunks = []
        
        for merged_text in merged:
            if not merged_text.strip():
                continue

            token_count = self.count_tokens(merged_text)
            
            if token_count > self.chunk_size:
                # Recursively chunk this split
                recursive_chunks = self._recursive_chunk(
                    merged_text,
                    level + 1,
                    file_id,
                )
                chunks.extend(recursive_chunks)
            else:
                # Create chunk from merged text
                chunks.append(Chunk(
                    chunk_id="_pending",
                    file_id=file_id,
                    text=merged_text,
                    chunk_index=0,  # Will be set by caller
                    metadata={
                        'level': level,
                        'token_count': token_count,
                        'strategy': 'recursive',
                    }
                ))
        
        return chunks
    
    def chunk_text(self, text: str, file_id: str, metadata: dict[str, Any]) -> list[Chunk]:
        """
        Chunk text using recursive strategy.
        
        Args:
            text: Full text to chunk
            file_id: ID of source file
            metadata: File metadata
            
        Returns:
            List of Chunk objects
        """
        if not text or not text.strip():
            return []
        
        logger.debug(f"Starting recursive chunking for text of length {len(text)}")
        
        # Recursively chunk text
        chunks = self._recursive_chunk(text, level=0, file_id=file_id)
        
        # Update chunks with file_id and proper indices
        for i, chunk in enumerate(chunks):
            chunk.chunk_id = self._generate_chunk_id(file_id, i)
            chunk.chunk_index = i
            chunk.metadata = {**metadata, **chunk.metadata}
        
        logger.debug(f"Created {len(chunks)} chunks using recursive chunking")
        return chunks
