import type { Nodes } from 'mdast';
import { gfmFootnote } from 'micromark-extension-gfm-footnote';
import { gfmTable } from 'micromark-extension-gfm-table';
import remarkMath from 'remark-math';
import remarkParse from 'remark-parse';
import { unified } from 'unified';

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

/**
 * A character in every placeholder that the text can't contain, so that no text is
 * taken for a placeholder. It is not a valid character, and is replaced in the input.
 */
const PLACEHOLDER_MARK = '\uFFFF';

/** Placeholder -> the text it stands for, in the order the segments were masked. */
type Masks = Map<string, string>;

function addMask(masks: Masks, prefix: string, value: string): string {
  // Numbered across all prefixes, so two passes can never hand out the same key.
  const key = `__${prefix}_${masks.size}${PLACEHOLDER_MARK}__`;
  masks.set(key, value);
  return key;
}

// Only what affects blocks: linking bare URLs and emphasis make long paragraphs slow to parse.
const MARKDOWN = unified()
  .use(remarkParse)
  .data({ micromarkExtensions: [gfmTable(), gfmFootnote(), { disable: { null: ['attention'] } }] });
const MARKDOWN_PARSER = MARKDOWN().freeze();
const MARKDOWN_MATH_PARSER = MARKDOWN().use(remarkMath).freeze();

/** Inline math in the delimiters remark-math needs: only $$ can have a $ inside, like the one in `\$5`. */
function inlineMath(body: string): string {
  return body.includes('$') ? `$$ ${body} $$` : `$${body}$`;
}

/** All nodes of a type, in the order of the text. */
function findNodes(node: Nodes, type: Nodes['type'] | 'math'): Nodes[] {
  if (node.type === type) return [node];
  return 'children' in node ? node.children.flatMap((child) => findNodes(child, type)) : [];
}

/**
 * Mask fenced and indented code blocks. Where a block starts and ends depends on the lists,
 * blockquotes, tables and paragraphs around it, so this asks the parser that renders the text.
 */
function maskCodeBlocks(src: string, masks: Masks): string {
  // Parsing takes time, and most text has nothing that could be a code block.
  if (!/`{3}|~{3}| {4}|\t/.test(src)) return src;

  // \[...\] becomes $$...$$ later. Both are two characters, so the positions stay the same.
  const text = src.replace(/\\\[([\s\S]*?)\\\]/g, (_match, body) => `$$${body}$$`);
  let tree = MARKDOWN_MATH_PARSER.parse(text);
  // A $$ that is never closed is escaped later, so the text after it is not math.
  const isClosed = ({ position }: Nodes) =>
    /\n[ \t>]*\${2,}[ \t]*$/.test(text.slice(position?.start.offset, position?.end.offset));
  if (!findNodes(tree, 'math').every(isClosed)) tree = MARKDOWN_PARSER.parse(src);

  const lines = src.split('\n');
  const result: string[] = [];
  let copied = 0;
  for (const { position } of findNodes(tree, 'code')) {
    if (!position) continue;
    // A block that its container ends can reach up to the start of the next line.
    const end = position.end.column === 1 ? position.end.line - 1 : position.end.line;
    result.push(...lines.slice(copied, position.start.line - 1));
    result.push(addMask(masks, 'CODE_BLOCK', lines.slice(position.start.line - 1, end).join('\n')));
    copied = end;
  }
  return [...result, ...lines.slice(copied)].join('\n');
}

/**
 * Utility: mask segments that must be preserved verbatim (fenced & inline code, math blocks).
 */
function maskCodeSegments(src: string) {
  const masks: Masks = new Map();

  // Inline code and math are matched in one pass, so whichever opens first wins:
  // `\(foo\)` in backticks is code, and backticks inside \(...\) are part of the math.
  // LaTeX delimiters are normalized to $$...$$ and $...$.
  const masked = maskCodeBlocks(src, masks).replace(
    /(?<![\\`])(`+)(?!`)(?:(?!\n[ \t]*\n)[\s\S])*?[^`]\1(?!`)|\$\$([\s\S]*?)\$\$|\\\[([\s\S]*?)\\\]|\\\(([\s\S]*?)\\\)/g,
    (match, backticks, dollarMath, bracketMath, parenMath) => {
      if (backticks) return addMask(masks, 'INLINE_CODE', match);
      if (parenMath !== undefined) return addMask(masks, 'INLINE_MATH', inlineMath(parenMath));
      return addMask(masks, 'DISPLAY_MATH', `$$${dollarMath ?? bracketMath}$$`);
    }
  );

  return { masked, masks };
}

/**
 * Mask inline math $...$ but only if it doesn't look like currency
 */
function maskInlineMath(src: string, masks: Masks, currencyMap: Map<string, string>): string {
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
    // Amounts in the formula go back as LaTeX, where a dollar sign is `\$`.
    const formula = body.replace(/(\\?)(__CURRENCY_\d+\uFFFF__)/g, (_match: string, _escape: string, ph: string) =>
      (currencyMap.get(ph) ?? '').replace('$', '\\$')
    );
    return addMask(masks, 'INLINE_MATH', inlineMath(formula));
  });
}

/**
 * A formula that can have an escaped dollar sign, like `$2 \times \$5 = \$10$`. In text like
 * `$5 or \$6 and $7`, the last $ can't close one. An amount like the `$5` in `$5 ($x$)` doesn't
 * match, so that the $ after it can still open a formula. The body can't contain inline code.
 */
const MATH_WITH_DOLLAR_SIGNS = (() => {
  const body = String.raw`(?:[^$\\\n${PLACEHOLDER_MARK}]|\\.)+`;
  const amount = String.raw`\d(?:[^$\\\n]|\\[^$\n])*\$`;
  return new RegExp(String.raw`(?<![\\$])\$(?![\s$,;:!?)\]}]|${amount})(${body})(?<![\s(\[{])\$(?![\d$])`, 'g');
})();

/** Mask formulas with an escaped dollar sign before the amounts in them are taken for currency. */
function maskMathWithDollarSigns(src: string, masks: Masks): string {
  return src.replace(MATH_WITH_DOLLAR_SIGNS, (match, body) =>
    body.includes('\\$') && /\\[a-zA-Z]|[=^_+*/<>]/.test(body) ? addMask(masks, 'INLINE_MATH', inlineMath(body)) : match
  );
}

const HIGH_CONFIDENCE_LATEX_COMMAND =
  /\\(?:iiint|iint|oint|int|sum|prod|lim|frac|sqrt|sin|cos|tan|sec|csc|cot|arcsin|arccos|arctan|ln|log|exp|Delta|nabla|partial)\b/;

/**
 * Wrap bare LaTeX expressions that are missing $ delimiters.
 * This runs after inline/display math is masked, so we can safely process
 * surrounding text without touching already-delimited math.
 */
function wrapBareLatexMathSegments(src: string): string {
  const placeholderPattern = /(__INLINE_MATH_\d+\uFFFF__|__DISPLAY_MATH_\d+\uFFFF__|__CURRENCY_\d+\uFFFF__)/g;
  const isPlaceholder = /^(__INLINE_MATH_\d+\uFFFF__|__DISPLAY_MATH_\d+\uFFFF__|__CURRENCY_\d+\uFFFF__)$/;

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
 * The start of an equation without $ delimiters, like `x^2 + y^2 =` or `a_1 =`.
 * A subscript needs a one-letter base and at most three characters, so that names
 * like `max_tokens` stay text. Without the `=` it still matches, so that a long sum
 * is not searched again from each of its terms. Text from a LaTeX command on is
 * matched too, as wrapBareLatexMathSegments wraps that as a whole.
 */
const BARE_EQUATION_START = (() => {
  const term = String.raw`(?:[a-zA-Z0-9]+ *\^ *[a-zA-Z0-9{}]+|\d*[a-zA-Z]_(?:\{[a-zA-Z0-9]+\}|[a-zA-Z0-9]{1,3}(?![a-zA-Z0-9_])))`;
  return new RegExp(
    String.raw`${HIGH_CONFIDENCE_LATEX_COMMAND.source}.*?(?=__(?:INLINE_MATH|DISPLAY_MATH|CURRENCY)_|$)` +
      String.raw`|(?<=^|\s)${term}(?: *[+\-*\/] *${term})*(?<equals> *=)?`,
    'gm'
  );
})();

/** The parts of an equation's right side. \p{Lo} covers scripts like Arabic and Chinese, which are not used in formulas. */
const EQUATION_TOKEN = new RegExp(
  [
    String.raw`(?<stop>\n|\$|__[A-Z]|\p{Lo}|[，。、；：！？،؛؟—]|--)`,
    String.raw`(?<open>\\left(?![a-zA-Z]) *(?:\\[a-zA-Z]+|\\?.)|\\langle\b|\\?[([{])`,
    String.raw`(?<close>\\right(?![a-zA-Z]) *(?:\\[a-zA-Z]+|\\?.)|\\rangle\b|\\?[)\]}])`,
    String.raw`(?<space>[^\S\n]+|\\[,;:! ])`,
    String.raw`(?<operator>[+*\/=<>×÷·^]|\\(?:cdot|times|div|pm|mp|leq?|geq?|neq?|approx|equiv)\b)`,
    String.raw`(?<minus>[-–−])`,
    String.raw`(?<punctuation>[.,;:!?])`,
    String.raw`(?<name>(?:(?!\p{Lo})\p{L})+)`,
    String.raw`\\[a-zA-Z]+|\\?.`,
  ].join('|'),
  'uy'
);

/** Names that belong to a formula even where a word would end it. */
const MATH_NAME =
  /^(?:sin|cos|tan|sec|csc|cot|arcsin|arccos|arctan|sinh|cosh|tanh|log|ln|exp|sqrt|alpha|beta|gamma|delta|epsilon|theta|lambda|mu|nu|xi|pi|rho|sigma|tau|phi|chi|psi|omega|[kMG]?Hz|[ckm]m|[km]g|ms|mol|[kM]?Pa|[kMG]?eV|[kM][JWN]|rad)$/i;

/** Words that go on with the sentence after a formula, rather than naming a quantity. */
const CONNECTIVE = /^(?:and|or|where|is|are|for|if|when|with|so|then|which|since|because|but|as|in)$/i;

/** Whether a name after a space goes on with the sentence instead of the formula. */
function isProse(name: string, before: 'operator' | 'minus' | '', src: string, end: number): boolean {
  const isArticle = /^[aI]$/.test(name);
  if ((name.length === 1 && !isArticle) || MATH_NAME.test(name)) return false;
  if (before === 'operator' || !/[\s.,;:!?)]/.test(src[end] ?? ' ')) return false;

  const following = /[^\S\n]+(\p{L}+)/uy;
  following.lastIndex = end;
  const next = following.exec(src)?.[1] ?? '';
  // `2 a s` and `b - a and` use the variable a, `4 a nice result` the article.
  if (isArticle) return next.length > 1 && !MATH_NAME.test(next) && !CONNECTIVE.test(next);
  // `y - rate` and `y - rate where` subtract a quantity, `4 - see below` goes on with the text.
  if (before === 'minus') {
    return /^(?:this|that|it)$/i.test(name) || CONNECTIVE.test(name) || (next !== '' && !CONNECTIVE.test(next));
  }
  return true;
}

/** Whether a bracket set apart by a space holds a remark, as in `x^2 = 9 (x is positive)`. */
function isRemark(content: string, before: 'operator' | 'minus' | ''): boolean {
  if (before === 'operator' || content.includes('\\')) return false;
  if (before === 'minus') return /\p{L}{2,}\s+\p{L}/u.test(content);
  return (content.match(/\p{L}{2,}/gu) ?? []).some((name) => !MATH_NAME.test(name));
}

/** The end of the bracket that opens at `start`, or -1. The limit keeps repeated open brackets fast. */
function findBracketEnd(src: string, start: number): number {
  const limit = start + 500;
  let depth = 0;
  let position = start;
  while (position < src.length && position < limit) {
    EQUATION_TOKEN.lastIndex = position;
    const groups = EQUATION_TOKEN.exec(src)?.groups;
    position = EQUATION_TOKEN.lastIndex;
    if (!groups || groups.stop) return -1;
    if (groups.open) depth++;
    if (groups.close && --depth === 0) return position;
  }
  return -1;
}

/**
 * Where the right side of an equation ends: at a word that doesn't belong to it, at
 * punctuation, at an unmatched bracket, at other math or code, or at the end of the
 * line. It is read once from left to right, so the time is linear in its length.
 */
function findEquationEnd(src: string, start: number): number {
  let end = start;
  let position = start;
  let before: 'operator' | 'minus' | '' = 'operator';
  let spaced = false;

  while (position < src.length) {
    EQUATION_TOKEN.lastIndex = position;
    const match = EQUATION_TOKEN.exec(src);
    if (!match?.groups) return end;
    const { stop, open, close, space, operator, minus, punctuation, name } = match.groups;
    const tokenStart = position;
    position = EQUATION_TOKEN.lastIndex;

    if (stop || close) return end;
    if (space) {
      spaced = true;
      continue;
    }
    if (operator) {
      before = 'operator';
    } else if (minus) {
      if (before !== 'operator') before = 'minus';
    } else if (punctuation && !(punctuation === '!' && /^ *[-+*/]/.test(src.slice(position, position + 4)))) {
      if (/\s/.test(src[position] ?? ' ')) return end;
    } else {
      if (open) {
        position = findBracketEnd(src, tokenStart);
        if (position === -1 || (spaced && isRemark(src.slice(tokenStart, position), before))) return end;
      } else if (name && spaced && isProse(name, before, src, position)) {
        return end;
      }
      // Only operands move the end, so a trailing operator or space is left out.
      end = position;
      before = '';
    }
    spaced = false;
  }
  return end;
}

/** Mask equations without $ delimiters as inline math. */
function maskBareEquations(src: string, masks: Masks): string {
  const starts = new RegExp(BARE_EQUATION_START);
  let result = '';
  let copied = 0;

  for (let match = starts.exec(src); match; match = starts.exec(src)) {
    if (!match.groups?.equals) continue;
    const rightSide = starts.lastIndex;
    const end = findEquationEnd(src, rightSide);
    if (end === rightSide) continue;
    starts.lastIndex = end;
    // A closing $ without an opening one: adding delimiters would only add more stray $.
    if (src[end] === '$') continue;
    result += src.slice(copied, match.index) + addMask(masks, 'INLINE_MATH', `$${src.slice(match.index, end)}$`);
    copied = end;
  }
  return result + src.slice(copied);
}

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

function unmaskCodeSegments(src: string, masks: Masks): string {
  // A masked segment can contain placeholders of segments masked before it.
  return src.replace(/__[A-Z]+_[A-Z]+_\d+\uFFFF__/g, (key) => unmaskCodeSegments(masks.get(key) ?? '', masks));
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
    // Normalize line endings, and keep the placeholder mark out of the text
    let processed = content.replace(/\r\n/g, '\n').replace(/\r/g, '\n').replaceAll(PLACEHOLDER_MARK, '\uFFFD');

    // 0a) Unwrap markdown tables that are incorrectly wrapped in code blocks
    //     LLMs sometimes wrap tables in ``` which prevents GFM table rendering
    processed = unwrapTablesFromCodeBlocks(processed);

    // 0b) Mask code blocks/inline code and display math FIRST so we never touch them during preprocessing
    //     This is critical for preserving $ symbols in Mermaid and other code blocks
    const { masked, masks } = maskCodeSegments(processed);
    processed = maskMathWithDollarSigns(masked, masks);
    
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
      const lph = `__CURRENCY_${idx++}${PLACEHOLDER_MARK}__`;
      const rph = `__CURRENCY_${idx++}${PLACEHOLDER_MARK}__`;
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
      const ph = `__CURRENCY_${idx++}${PLACEHOLDER_MARK}__`;
      currencyMap.set(ph, match);
      return ph;
    });

    // Now mask inline math (currency is already protected)
    processed = maskInlineMath(processed, masks, currencyMap);

    // Mask equations like "x^2 + y^2 = z^2" first, so that LaTeX commands in them stay part of them.
    processed = maskBareEquations(processed, masks);

    // Wrap remaining bare LaTeX in text segments (outside already-masked math).
    processed = wrapBareLatexMathSegments(processed);
    
    // Auto-detect and wrap common math patterns that might not have delimiters
    const mathPatterns = [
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
    processed = processed.replace(/__CURRENCY_\d+\uFFFF__/g, (ph) => (currencyMap.get(ph) ?? '').replace(/\$/g, '&#36;'));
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
