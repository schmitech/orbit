/**
 * Detect if content inside a code block is actually a markdown table that should be rendered
 * as a GFM table rather than as code. This handles cases where LLMs wrap tables in code blocks.
 */
function isMarkdownTableContent(content: string): boolean {
  const lines = content.trim().split('\n');
  if (lines.length < 2) return false;

  // Check if first line looks like a table header (starts with | and has multiple |)
  const firstLine = lines[0].trim();
  if (!firstLine.startsWith('|') || (firstLine.match(/\|/g) || []).length < 2) {
    return false;
  }

  // Check if second line is a separator row (contains |, -, and optionally :)
  const secondLine = lines[1].trim();
  if (!secondLine.startsWith('|') || !/^[\s|:|-]+$/.test(secondLine) || !secondLine.includes('-')) {
    return false;
  }

  // Check remaining lines also look like table rows
  for (let i = 2; i < lines.length; i++) {
    const line = lines[i].trim();
    if (line === '') continue; // Allow empty lines
    if (!line.startsWith('|')) return false;
  }

  return true;
}

/**
 * Unwrap markdown tables that are incorrectly wrapped in fenced code blocks.
 * LLMs sometimes wrap tables in ```...``` which prevents them from being rendered as GFM tables.
 */
function unwrapTablesFromCodeBlocks(src: string): string {
  // Match fenced code blocks (``` or ~~~) without a language specifier or with empty language
  // that contain what looks like a markdown table
  return src.replace(
    /(^|\n)(```|~~~)\s*\n([\s\S]*?)\n\2(\n|$)/g,
    (match, prefix, _fence, content, suffix) => {
      // Check if the content is a markdown table
      if (isMarkdownTableContent(content)) {
        // Unwrap the table - return it without the code fences
        // Add blank lines around it to ensure proper GFM parsing
        return `${prefix}\n${content.trim()}\n${suffix}`;
      }
      // Not a table, keep the code block as-is
      return match;
    }
  );
}

/** Placeholder -> the text it stands for, in the order the segments were masked. */
type Masks = Map<string, string>;

function addMask(masks: Masks, prefix: string, value: string): string {
  // Numbered across all prefixes, so two passes can never hand out the same key.
  const key = `__${prefix}_${masks.size}__`;
  masks.set(key, value);
  return key;
}

/**
 * Mask fenced code blocks, including those inside lists and blockquotes.
 * As in Markdown, a block ends at a fence of the same character that is at least
 * as long as the opening one, or at the end of the text.
 */
function maskFencedCode(src: string, masks: Masks): string {
  const result: string[] = [];
  let block: string[] = [];
  let fence = '';

  for (const line of src.split('\n')) {
    if (!fence) {
      const opening = /^(?:[ \t]*(?:>|[-*+][ \t]|\d+[.)][ \t]))*[ \t]*(`{3,}(?=[^`]*$)|~{3,})/.exec(line);
      if (!opening) {
        result.push(line);
        continue;
      }
      fence = opening[1];
      block = [line];
      continue;
    }

    block.push(line);
    const closing = /^[ \t>]*(`{3,}|~{3,})[ \t]*$/.exec(line);
    if (closing && closing[1].startsWith(fence)) {
      result.push(addMask(masks, 'FENCED_CODE', block.join('\n')));
      fence = '';
    }
  }

  if (fence) result.push(addMask(masks, 'FENCED_CODE', block.join('\n')));
  return result.join('\n');
}

/**
 * Utility: mask segments that must be preserved verbatim (fenced & inline code, math blocks).
 */
function maskCodeSegments(src: string) {
  const masks: Masks = new Map();

  // Inline code and math are matched in one pass, so whichever opens first wins:
  // `\(foo\)` in backticks is code, and backticks inside \(...\) are part of the math.
  // LaTeX delimiters are normalized to $$...$$ and $...$.
  const masked = maskFencedCode(src, masks).replace(
    /(?<![\\`])(`+)(?!`)(?:(?!\n[ \t]*\n)[\s\S])*?[^`]\1(?!`)|\$\$([\s\S]*?)\$\$|\\\[([\s\S]*?)\\\]|\\\(([\s\S]*?)\\\)/g,
    (match, backticks, dollarMath, bracketMath, parenMath) => {
      if (backticks) return addMask(masks, 'INLINE_CODE', match);
      if (parenMath !== undefined) return addMask(masks, 'INLINE_MATH', `$${parenMath}$`);
      return addMask(masks, 'DISPLAY_MATH', `$$${dollarMath ?? bracketMath}$$`);
    }
  );

  return { masked, masks };
}

/**
 * Mask inline math $...$ but only if it doesn't look like currency
 */
function maskInlineMath(src: string, masks: Masks): string {
  // Mask inline math $...$ (but not $$...$$ which are already masked)
  // Only mask if it doesn't look like currency (must be ONLY a number, not starting with a number)
  return src.replace(/(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)/g, (_m, body) => {
    const trimmed = body.trim();
    // Don't mask if it looks like currency (must be ONLY digits, commas, decimals, and optional suffixes)
    // This regex matches the full currency pattern: digits (with commas), optional decimals, optional k/m/b suffix
    // It must match the ENTIRE string, not just the start
    const looksLikeCurrency = /^-?\d{1,3}(?:,\d{3})*(?:\.\d+)?(?:\s?[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion)?$/.test(trimmed);
    if (looksLikeCurrency) return _m;

    // Preserve original LaTeX exactly; escaping here can break valid commands like `\,` and `\left`.
    return addMask(masks, 'INLINE_MATH', `$${body}$`);
  });
}

const HIGH_CONFIDENCE_LATEX_COMMAND =
  /\\(?:iiint|iint|oint|int|sum|prod|lim|frac|sqrt|sin|cos|tan|sec|csc|cot|arcsin|arccos|arctan|ln|log|exp|Delta|nabla|partial)\b/;

/**
 * Wrap bare LaTeX expressions that are missing $ delimiters.
 * This runs after inline/display math is masked, so we can safely process
 * surrounding text without touching already-delimited math.
 */
function wrapBareLatexMathSegments(src: string): string {
  const placeholderPattern = /(__INLINE_MATH_\d+__|__DISPLAY_MATH_\d+__|__CURRENCY_\d+__)/g;
  const isPlaceholder = /^(__INLINE_MATH_\d+__|__DISPLAY_MATH_\d+__|__CURRENCY_\d+__)$/;

  return src
    .split('\n')
    .map((line) => {
      if (!HIGH_CONFIDENCE_LATEX_COMMAND.test(line)) return line;

      return line
        .split(placeholderPattern)
        .map((segment) => {
          if (!segment || isPlaceholder.test(segment)) return segment;
          if (!HIGH_CONFIDENCE_LATEX_COMMAND.test(segment)) return segment;
          if (segment.includes('$')) return segment;

          return segment.replace(
            /\\(?:iiint|iint|oint|int|sum|prod|lim|frac|sqrt|sin|cos|tan|sec|csc|cot|arcsin|arccos|arctan|ln|log|exp|Delta|nabla|partial)\b[^\n]*/g,
            (expr) => {
              const trimmed = expr.trimEnd();
              if (!trimmed) return expr;
              return `$${trimmed}$${expr.slice(trimmed.length)}`;
            }
          );
        })
        .join('');
    })
    .join('\n');
}

/**
 * An equation without $ delimiters, like `x^2 + y^2 = z^2` or `a_1 = 3`.
 * A subscript needs a one-letter base and at most three characters, so that names
 * like `max_tokens` stay text. The right side ends where the sentence goes on: at a
 * word that doesn't follow an operator, at punctuation, at other math or code, or
 * at the end of the line. The repeats inside it are bounded to keep it linear.
 */
const BARE_EQUATION = (() => {
  const term = String.raw`(?:[a-zA-Z0-9]+ *\^ *[a-zA-Z0-9{}]+|\d*[a-zA-Z]_(?:\{[a-zA-Z0-9]+\}|[a-zA-Z0-9]{1,3}(?![a-zA-Z0-9_])))`;
  // \p{Lo} covers scripts like Arabic and Chinese, which are not used in formulas.
  const word = String.raw`\p{Lo}|(?<![+*\/×÷·]\s{0,2})\s\(?(?:[aI]|(?!(?:sin|cos|tan|log|ln|exp|sqrt)\s)\p{L}{2,})(?![^\s.,;:!?)])`;
  const sentence = String.raw`[\s.,;:!?–—\-]{0,4}(?:${word}|$)|\s{0,4}(?:[.,;:!?]\s|[，。、；：！？،؛؟]|__[A-Z])`;
  return new RegExp(
    String.raw`(?:^|\s)(${term}(?: *[+\-*\/] *${term})* *= *(?:(?!${sentence})[^$\n])+)(?=${sentence})(?!__)`,
    'gmu'
  );
})();

/**
 * Repair malformed inline math where a single equation is accidentally split
 * into nested `$...$` segments, e.g.:
 * `$A = $B$ + C$` -> `$A = B + C$`
 */
function fixNestedInlineMathDelimiters(src: string): string {
  return src.replace(
    /\$([^$\n]*?)\s*=\s*\$([^$\n]+)\$\s*([^$\n]*?)\$/g,
    (_m, left, middle, right) => {
      const normalizedLeft = String(left).trimEnd();
      const normalizedMiddle = String(middle).trim();
      const normalizedRight = String(right).trim();
      const rhs = [normalizedMiddle, normalizedRight].filter(Boolean).join(' ');
      return `$${normalizedLeft} = ${rhs}$`;
    }
  );
}

/**
 * Ensure Markdown tables start on their own line even if the LLM placed them
 * immediately after punctuation like ":" without a newline.
 */
function normalizeInlineTables(src: string) {
  const lines = src.split('\n');

  // First pass: handle tables on the same line as preceding text (e.g., "Table: | Col |")
  for (let i = 0; i < lines.length - 1; i++) {
    const line = lines[i];
    const nextLine = lines[i + 1] ?? '';
    if (!line || !nextLine) continue;

    const nextTrim = nextLine.trim();
    const looksLikeSeparator =
      nextTrim.startsWith('|') &&
      nextTrim.includes('-');
    if (!looksLikeSeparator) continue;

    const firstPipe = line.indexOf('|');
    if (firstPipe <= 0) continue; // Already at start or no table detected

    const prefix = line.slice(0, firstPipe);
    if (!prefix || prefix.trim() === '') continue;

    const trimmedPrefix = prefix.trim();
    const prefixWithoutSpaces = trimmedPrefix.replace(/\s+/g, '');
    const isBlockQuotePrefix = prefixWithoutSpaces !== '' && /^[>]+$/.test(prefixWithoutSpaces);
    const isListPrefix = /^[-*+]\s*$/.test(trimmedPrefix);
    const isOrderedListPrefix = /^\d+\.\s*$/.test(trimmedPrefix);
    if (isBlockQuotePrefix || isListPrefix || isOrderedListPrefix) continue;

    const tableHeader = line.slice(firstPipe);
    const pipeCount = (tableHeader.match(/\|/g) || []).length;
    if (pipeCount < 2) continue; // Need at least header + one column separator

    const beforeLine = prefix.replace(/\s+$/, '');
    const normalizedHeader = tableHeader.replace(/^\s+/, '');
    if (!beforeLine) continue;

    lines.splice(i, 1, beforeLine, normalizedHeader);
    i++; // Skip past the newly inserted header line
  }

  // Second pass: ensure blank line before tables that start with | on their own line
  // This handles cases like:
  //   some text
  //   | Header | Header |
  //   |--------|--------|
  // Which need a blank line before the table for GFM to recognize it
  const result: string[] = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const lineTrim = line.trim();
    const nextLine = lines[i + 1] ?? '';
    const nextTrim = nextLine.trim();

    // Check if this line is a table header row (starts with |, has multiple |, followed by separator row)
    const isTableHeader =
      lineTrim.startsWith('|') &&
      (lineTrim.match(/\|/g) || []).length >= 2 &&
      nextTrim.startsWith('|') &&
      /^[\s|:-]+$/.test(nextTrim) &&
      nextTrim.includes('-');

    if (isTableHeader && result.length > 0) {
      const prevLine = result[result.length - 1];
      // If previous line is not empty and not already a blank line, insert one
      if (prevLine.trim() !== '') {
        result.push('');
      }
    }

    result.push(line);
  }

  return result.join('\n');
}

const LATEX_ENVIRONMENTS = [
  'aligned',
  'align',
  'align*',
  'array',
  'cases',
  'pmatrix',
  'bmatrix',
  'vmatrix',
  'Vmatrix',
  'matrix',
  'smallmatrix',
  'gather',
  'gather*',
  'multline',
  'multline*',
  'split',
  'flalign',
  'flalign*',
  'eqnarray',
  'equation',
  'equation*',
];

function wrapLatexEnvironments(src: string, masks: Masks) {
  if (!LATEX_ENVIRONMENTS.length) return src;
  const envPattern = LATEX_ENVIRONMENTS.join('|');
  const regex = new RegExp(String.raw`\\begin\{(${envPattern})\}([\s\S]*?)\\end\{\1\}`, 'g');

  return src.replace(regex, (match, _env, _body, offset, source) => {
    const before = source.slice(0, offset);
    const after = source.slice(offset + match.length);

    // Check if already wrapped in display math ($$ or \[...\])
    // Case 1: $$ or \[ immediately before (with optional whitespace)
    const hasDisplayStart = /(\$\$|\\\[)\s*$/.test(before);
    const hasDisplayEnd = /^\s*(\$\$|\\\])/.test(after);

    if (hasDisplayStart && hasDisplayEnd) {
      return match;
    }

    // Case 2: Check if we're anywhere inside \[...\] block
    // Find the last \[ and \] before our position
    const lastOpenBracket = before.lastIndexOf('\\[');
    const lastCloseBracket = before.lastIndexOf('\\]');
    const isInsideBracketMath = lastOpenBracket > lastCloseBracket && lastOpenBracket !== -1;

    if (isInsideBracketMath) {
      // Verify there's a closing \] after the environment
      const hasClosingBracket = /\\]/.test(after);
      if (hasClosingBracket) {
        return match;
      }
    }

    // Case 3: Check if inside display math $$...$$ that wasn't at boundary
    // Find matching $$ pairs before our position
    const displayMathPattern = /\$\$/g;
    let displayCount = 0;
    while (displayMathPattern.exec(before) !== null) {
      displayCount++;
    }
    const isInsideDisplayMath = displayCount % 2 === 1;

    if (isInsideDisplayMath) {
      const hasClosingDisplay = /\$\$/.test(after);
      if (hasClosingDisplay) {
        return match;
      }
    }

    // Case 4: Check if inside inline math ($...$)
    // Remove $$ first to avoid double-counting, then count single $
    const beforeWithoutDisplay = before.replace(/\$\$/g, '__DD__');
    // Also remove escaped \$ signs
    const beforeClean = beforeWithoutDisplay.replace(/\\\$/g, '__ES__');
    // Count unescaped single $ signs
    const dollarMatches = beforeClean.match(/\$/g) || [];
    const isInsideInlineMath = dollarMatches.length % 2 === 1;

    if (isInsideInlineMath) {
      const afterWithoutDisplay = after.replace(/\$\$/g, '__DD__');
      const afterClean = afterWithoutDisplay.replace(/\\\$/g, '__ES__');
      const hasClosingDollar = /^[^$]*\$(?!\$)/.test(afterClean);
      if (hasClosingDollar) {
        // Already inside inline math - leave it alone for KaTeX to handle
        return match;
      }
    }

    return addMask(masks, 'LATEX_ENV', `\n$$\n${match.trim()}\n$$\n`);
  });
}

function unmaskCodeSegments(src: string, masks: Masks) {
  // Newest first: a masked segment can contain placeholders of segments masked before it.
  for (const [k, v] of [...masks].reverse()) {
    const pattern = new RegExp(k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g');
    src = src.replace(pattern, () => v);
  }
  return src;
}

/**
 * While a response is streaming, split off a trailing block that is still
 * "in progress" (an unterminated fenced code block, or a table whose last
 * row hasn't been followed by a blank/non-table line yet) so the caller can
 * hold it back instead of feeding it to react-markdown. Without this, tables
 * grow row-by-row and fenced mermaid/chart blocks re-render on every partial,
 * often-invalid chunk, which is what causes the visible shaking/flicker (and
 * raw, unrendered notation) while streaming. Once the block is complete it
 * moves into `stable` and renders once, in its final form.
 */
export function splitPendingStreamBlock(content: string): { stable: string; pending: string } {
  const lines = content.split('\n');

  // An odd number of fence delimiters (``` or ~~~) means the last one opened
  // a code block that hasn't been closed yet.
  let fenceOpenAt = -1;
  for (let i = 0; i < lines.length; i++) {
    if (/^(```|~~~)/.test(lines[i].trim())) {
      fenceOpenAt = fenceOpenAt === -1 ? i : -1;
    }
  }
  if (fenceOpenAt !== -1) {
    return {
      stable: lines.slice(0, fenceOpenAt).join('\n'),
      pending: lines.slice(fenceOpenAt).join('\n'),
    };
  }

  // A run of "|"-prefixed lines at the very end of the content, with no
  // trailing blank line, means the table may still be gaining rows.
  let i = lines.length - 1;
  while (i >= 0 && lines[i].trim() === '') i--;
  let tableStartAt = -1;
  while (i >= 0 && lines[i].trim().startsWith('|')) {
    tableStartAt = i;
    i--;
  }
  if (tableStartAt !== -1) {
    return {
      stable: lines.slice(0, tableStartAt).join('\n'),
      pending: lines.slice(tableStartAt).join('\n'),
    };
  }

  // If the content ends right on a fence delimiter, the fence count above was
  // even, so this trailing delimiter is a closer, not an opener - the block
  // it closes is already complete. Don't let the generic paragraph rule below
  // swallow it back into `pending` just because no blank line follows yet.
  let lastNonBlankAt = lines.length - 1;
  while (lastNonBlankAt >= 0 && lines[lastNonBlankAt].trim() === '') lastNonBlankAt--;
  if (lastNonBlankAt >= 0 && /^(```|~~~)/.test(lines[lastNonBlankAt].trim())) {
    return { stable: content, pending: '' };
  }

  // Keep the active prose block out of react-markdown as well. A streamed
  // paragraph is the most common case, and reparsing it for every token can
  // replace inline nodes (links, emphasis, math) repeatedly, which looks like
  // text flicker even though the final markup is valid. The block is held
  // back and parsed once the next blank line (or the final non-streaming
  // render) arrives.
  let paragraphStartAt = lines.length - 1;
  while (paragraphStartAt >= 0 && lines[paragraphStartAt].trim() !== '') {
    paragraphStartAt--;
  }
  paragraphStartAt++;
  if (paragraphStartAt < lines.length) {
    return {
      stable: lines.slice(0, paragraphStartAt).join('\n'),
      pending: lines.slice(paragraphStartAt).join('\n'),
    };
  }

  return { stable: content, pending: '' };
}

/**
 * Enhanced markdown preprocessing that handles both currency and math notation
 * without clobbering each other.
 */
export const preprocessMarkdown = (content: string): string => {
  if (!content || typeof content !== 'string') return '';

  try {
    // Normalize line endings
    let processed = content.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

    // 0a) Unwrap markdown tables that are incorrectly wrapped in code blocks
    //     LLMs sometimes wrap tables in ``` which prevents GFM table rendering
    processed = unwrapTablesFromCodeBlocks(processed);

    // 0b) Mask code blocks/inline code and display math FIRST so we never touch them during preprocessing
    //     This is critical for preserving $ symbols in Mermaid and other code blocks
    const { masked, masks } = maskCodeSegments(processed);
    processed = masked;
    
    // Convert HTML <br> tags into newline characters so they render like real line breaks
    processed = processed.replace(/<br\s*\/?>/gi, '\n');

    // Fix malformed inline-math delimiters like "\ne$ -1" that prematurely close math.
    processed = processed.replace(/\\(ne|neq)\$(?=\s*[-+0-9A-Za-z(])/g, '\\$1');
    // Fix malformed nested inline delimiters like `$A = $B$ + C$`.
    processed = fixNestedInlineMathDelimiters(processed);
    
    // LLMs sometimes keep the first table row on the same line as preceding text (e.g. "Table: | Col |")
    // ReactMarkdown expects the table to start on a fresh line, so split those constructs.
    processed = normalizeInlineTables(processed);
    
    // Wrap standalone LaTeX environments (aligned, cases, matrices, etc.) in display math fences
    // so KaTeX can parse them reliably, but skip anything that's already wrapped.
    processed = wrapLatexEnvironments(processed, masks);
    
    // 0.5) Process currency BEFORE masking inline math to avoid conflicts
    //      Temporarily replace currency with placeholders
    const currencyMap = new Map<string, string>();
    let idx = 0;

    // Range helper: replace ranges like $5-$10 or $5–$10 with placeholders for BOTH sides
    // Currency pattern: must be followed by space, punctuation, end of string, or valid suffix (k/m/b)
    // Must NOT be followed by a letter (unless it's a valid suffix)
    const currencyCore = String.raw`-?\$\(?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?(?:\s?(?:[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion))?|\$-?\d+(?:\.\d+)?(?:\s?(?:[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion))?`;
    const rangeRegex = new RegExp(
      String.raw`(${currencyCore})(\s?[–-]\s?)(${currencyCore})`,
      'g'
    );

    processed = processed.replace(rangeRegex, (_m, left, dash, right) => {
      const lph = `__CURRENCY_${idx++}__`;
      const rph = `__CURRENCY_${idx++}__`;
      currencyMap.set(lph, left);
      currencyMap.set(rph, right);
      return `${lph}${dash}${rph}`;
    });

    // Single currency amounts - must be followed by space, punctuation, or end of string
    // Use negative lookahead to ensure it's not followed by a letter (unless it's a valid suffix)
    const singleCurrencyRegex = new RegExp(
      String.raw`-?\$\(?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?(?:\s?(?:[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion))?(?!\w)|\$-?\d+(?:\.\d+)?(?:\s?(?:[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion))?(?!\w)`,
      'g'
    );
    processed = processed.replace(singleCurrencyRegex, (match, offset, string) => {
      // Double-check: if followed by a letter (and not a valid suffix), it's not currency
      const afterMatch = string.substring(offset + match.length);
      if (afterMatch.match(/^[a-zA-Z]/) && !match.match(/[KMBkmb]|[Kk]ilo|[Mm]illion|[Bb]illion$/)) {
        return match; // Don't replace, it's probably part of math like $10n$
      }
      const ph = `__CURRENCY_${idx++}__`;
      currencyMap.set(ph, match);
      return ph;
    });

    // Now mask inline math (currency is already protected)
    processed = maskInlineMath(processed, masks);

    // Wrap remaining bare LaTeX in text segments (outside already-masked math).
    processed = wrapBareLatexMathSegments(processed);
    
    // Auto-detect and wrap common math patterns that might not have delimiters
    // This helps catch expressions like "x^2 + y^2 = z^2" and wrap them properly
    const mathPatterns = [
      BARE_EQUATION,
      // Fractions not already wrapped
      /(?:^|\s)(\\frac\{[^}]+\}\{[^}]+\})(?:\s|$)/g,
      // Square roots, integrals, sums not already wrapped
      /(?:^|\s)(\\(?:sqrt|int|sum|prod|lim|log|ln|sin|cos|tan|exp)\b[^$\n]{0,50})(?:\s|$)/g,
    ];
    
    // Wrap detected patterns in $ delimiters if not already wrapped
    mathPatterns.forEach(pattern => {
      processed = processed.replace(pattern, (match, expr) => {
        // Check if already wrapped in $ or $$
        if (match.includes('$')) return match;
        // Skip masked segments to avoid producing nested math delimiters after unmasking.
        if (match.includes('__INLINE_MATH_') || match.includes('__DISPLAY_MATH_') || match.includes('__CURRENCY_')) {
          return match;
        }
        return match.replace(expr, `$${expr}$`);
      });
    });

    // 1) Protect stray $ that aren't math (e.g., isolated dollar signs in prose)
    //    If we see $word$ that doesn't look like math, escape both sides.
    //    Skip if it's already a placeholder (currency or math)
    processed = processed.replace(
      /(?<!\\)\$(?!\$)([^$\n]*?)(?<!\\)\$(?!\$)/g,
      (m, inner) => {
        // Skip if this is already a placeholder
        if (m.includes('__CURRENCY_') || m.includes('__INLINE_MATH_') || m.includes('__DISPLAY_MATH_')) {
          return m;
        }
        
        // Handle empty math blocks - leave them as-is (KaTeX will handle them)
        if (inner.trim() === '') {
          return m;
        }
        
        // Much more aggressive math detection - assume math unless it's clearly currency
        const isLikelyCurrency = /^\d+(?:,\d{3})*(?:\.\d{2})?$/.test(inner.trim());
        const hasBackslash = /\\/.test(inner);
        const hasMathOperators = /[+\-*/=<>^_{}()]/.test(inner);
        const hasLettersAndNumbers = /[a-zA-Z].*\d|\d.*[a-zA-Z]/.test(inner);
        const hasGreekLetters = /\\(?:alpha|beta|gamma|delta|epsilon|theta|lambda|mu|pi|sigma|omega)/.test(inner);
        const hasMathFunctions = /\\(?:frac|sqrt|sum|int|lim|log|ln|sin|cos|tan|exp)/.test(inner);
        const isSingleLetterVariable = /^[A-Za-z]$/.test(inner.trim());
        
        // It's probably math if it has any math-like characteristics
        const isProbablyMath = !isLikelyCurrency && (
          hasBackslash || 
          hasMathOperators || 
          hasLettersAndNumbers || 
          hasGreekLetters || 
          hasMathFunctions ||
          isSingleLetterVariable ||
          inner.length > 1 // Single characters are likely variables unless clearly non-math
        );
        
        if (isProbablyMath) return m;
        return `\\$${inner}\\$`;
      }
    );

    // 1.5) Escape stray double-dollar markers that appear inline with text and have no closing pair
    processed = processed
      .split('\n')
      .map((line) => {
        const firstIndex = line.indexOf('$$');
        if (firstIndex === -1) return line;
        if (line.trim() === '$$') return line; // display math fence on its own line
        const secondIndex = line.indexOf('$$', firstIndex + 2);
        if (secondIndex !== -1) return line; // already has a matching pair on the same line
        return line.replace('$$', '\\$\\$');
      })
      .join('\n');

    // 3) Restore currency placeholders but convert '$' into HTML entities so remark-math never
    //    interprets them as inline math delimiters. Strip any escaping slashes that users provided.
    currencyMap.forEach((original, ph) => {
      const entitySafe = original.replace(/\$/g, '&#36;');
      processed = processed.replace(new RegExp(ph.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g'), entitySafe);
    });
    processed = processed.replace(/\\&#36;/g, '&#36;');

    // 5) Unmask code segments
    processed = unmaskCodeSegments(processed, masks);

    // 6) Final tidy
    processed = processed.trimEnd() + '\n';
    return processed;
  } catch (err) {
    console.warn('Error preprocessing markdown:', err);
    return content;
  }
};

/**
 * Utility: detect likely math without false positives from currency
 */
export const containsMathNotation = (text: string): boolean => {
  const withoutCurrency = text.replace(/\$\s?\d+(?:,\d{3})*(?:\.\d+)?\b/gi, '');
  const patterns = [
    /\$\$[\s\S]+?\$\$/,
    /(?<!\\)\$[^$\n]+?(?<!\\)\$/,
    /\\\[[\s\S]+?\\\]/,
    /\\\([^)]+?\\\)/,
  ];
  return patterns.some((re) => re.test(withoutCurrency));
};
