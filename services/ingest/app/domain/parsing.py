import hashlib
import io
import math
import re
from bisect import bisect_left, bisect_right

from app.domain.errors import PipelineError


def parse_file(data: bytes, mime: str):
    pages = []
    try:
        if mime == 'application/pdf':
            import pymupdf
            with pymupdf.open(stream=data, filetype='pdf') as pdf:
                for number, page in enumerate(pdf, 1):
                    lines = []
                    blocks = page.get_text('dict')['blocks']
                    sizes = [s['size'] for b in blocks if 'lines' in b for l in b['lines'] for s in l['spans']]
                    body = sorted(sizes)[len(sizes)//2] if sizes else 12
                    for block in blocks:
                        for line in block.get('lines', []):
                            spans = line['spans']
                            text = ''.join(s['text'] for s in spans).strip()
                            if text:
                                prefix = '## ' if max(s['size'] for s in spans) > body * 1.15 else ''
                                lines.append(prefix + text)
                    tables = page.find_tables()
                    for table in tables.tables:
                        rows = table.extract()
                        if rows:
                            lines.append('\n'.join('| ' + ' | '.join(str(c or '') for c in r) + ' |' for r in rows))
                    pages.append(f'<!-- page:{number:d} -->\n' + '\n\n'.join(lines))
                count = len(pdf)
            markdown = '\n\n'.join(pages)
        elif mime == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            document = Document(io.BytesIO(data))
            lines = []
            for block in document.iter_inner_content():
                if isinstance(block, Paragraph):
                    style = block.style.name if block.style else ''
                    level = int(style[-1]) if style.startswith('Heading ') and style[-1].isdigit() else 0
                    lines.append(('#' * level + ' ' if level else '') + block.text)
                elif isinstance(block, Table):
                    rows = ['| ' + ' | '.join(c.text.replace('\n', ' ') for c in r.cells) + ' |' for r in block.rows]
                    if rows:
                        rows.insert(1, '| ' + ' | '.join('---' for _ in block.rows[0].cells) + ' |')
                    lines.extend(rows)
            markdown, count = '\n\n'.join(lines), 1
        elif mime in {'text/markdown', 'text/x-markdown', 'text/plain', 'text/html'}:
            markdown, count = data.decode('utf-8-sig'), 1
        else:
            raise PipelineError('UNSUPPORTED_MIME', 'Unsupported document MIME')
        if not re.sub(r'<!--.*?-->', '', markdown, flags=re.DOTALL).strip():
            raise PipelineError('EMPTY_DOCUMENT', 'Document contains no text')
        toc = []
        for match in re.finditer(r'^(#{1,6})\s+(.+)$', markdown, re.MULTILINE):
            toc.append({'title': match[2], 'level': len(match[1]), 'anchor': '#heading-' + str(match.start()), 'children': []})
        return {'markdown': markdown, 'toc': toc, 'page_count': count}
    except PipelineError:
        raise
    except Exception as exc:
        raise PipelineError('PARSE_FAILED', 'Unable to parse document') from exc


def chunk_markdown(markdown, document_id, version_id, space_id, title='Document', acl=None):
    headings = list(re.finditer(r'^(#{1,3})\s+(.+)$', markdown, re.MULTILINE))
    boundaries = [0] + [m.start() for m in headings if len(m[1]) in (2, 3) and m.start() > 0] + [len(markdown)]
    # Merge short neighbouring sections; split long sections at word boundaries.
    sections, start = [], 0
    for end in boundaries[1:]:
        if end - start >= 2000:
            sections.append((start, end))
            start = end
    if start < len(markdown):
        if sections and len(markdown) - start < 1600 and len(markdown) - sections[-1][0] <= 3600:
            sections[-1] = (sections[-1][0], len(markdown))
        else:
            sections.append((start, len(markdown)))
    ranges = []
    for start, end in sections:
        while end - start > 3200:
            stop = start + 2800
            stop = markdown.rfind(' ', start + 2400, stop) or stop
            if stop <= start:
                stop = start + 2800
            if end - stop + 336 < 1600:
                stop = end - 1600 + 336
            if end - stop < 1600 and end - start <= 3600:
                break
            ranges.append((start, stop))
            start = stop - 336  # 12% of the target 2800 characters.
        if end > start:
            ranges.append((start, end))
    chunks = []
    page_marks = list(re.finditer(r'<!-- page:(\d+) -->', markdown))
    for ordinal, (start, end) in enumerate(ranges):
        text = markdown[start:end]
        path = [title or 'Document']
        for h in headings:
            if h.start() > start:
                break
            level = len(h[1])
            path = path[:level]
            path.append(h[2])
        digest = hashlib.sha256(text.encode()).hexdigest()
        chunk_id = hashlib.sha256(f'{document_id}:{version_id}:{ordinal}:{digest}'.encode()).hexdigest()
        page_from = max([int(m[1]) for m in page_marks if m.start() <= start] or [1])
        page_to = max([int(m[1]) for m in page_marks if m.start() < end] or [page_from])
        chunks.append({'chunk_id': chunk_id, 'document_id': document_id, 'version_id': version_id,
                       'space_id': space_id, 'ordinal': ordinal, 'heading_path': ' > '.join(path), 'text': text,
                       'token_count': math.ceil(len(text)/4), 'anchor': '#chunk-' + chunk_id[:8],
                       'content_hash': digest, 'page_from': page_from, 'page_to': page_to,
                       'char_start': start, 'char_end': end, 'acl': acl or []})
    return chunks


def anchor_markdown(parsed, chunks):
    markdown = parsed['markdown']
    insertions = {}
    for chunk in chunks:
        insertions.setdefault(chunk['char_start'], []).append(
            f'<a id="{chunk["anchor"].removeprefix("#")}"></a>\n')
    for match in re.finditer(r'^(#{1,6})\s+(.+)$', markdown, re.MULTILINE):
        insertions.setdefault(match.start(), []).append(
            f'<a id="heading-{match.start()}"></a>\n')

    positions = sorted(insertions)
    parts, added, cursor = [], [0], 0
    for position in positions:
        markers = ''.join(insertions[position])
        parts.extend((markdown[cursor:position], markers))
        added.append(added[-1] + len(markers))
        cursor = position
    parts.append(markdown[cursor:])
    parsed['markdown'] = ''.join(parts)

    for chunk in chunks:
        # Starts exclude markers at their boundary; ends exclude markers belonging
        # to the next range. Interior markers count, including overlapping chunks.
        start, end = chunk['char_start'], chunk['char_end']
        chunk['char_start'] = start + added[bisect_right(positions, start)]
        chunk['char_end'] = end + added[bisect_left(positions, end)]

    # Build the TOC from the inserted heading markers in the final markdown.
    parsed['toc'] = [
        {'title': match[3], 'level': len(match[2]), 'anchor': '#' + match[1], 'children': []}
        for match in re.finditer(r'<a id="(heading-\d+)"></a>\n(#{1,6})\s+(.+)$',
                                 parsed['markdown'], re.MULTILINE)
    ]
