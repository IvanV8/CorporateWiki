import io
import math
from itertools import pairwise

import pytest

from app.domain.errors import PipelineError
from app.domain.parsing import chunk_markdown, parse_file


def test_structured_chunks_are_stable_and_located():
    markdown = '# Handbook\n\n## Leave\n' + ('Annual leave policy. ' * 900) + '\n### Pay\n' + ('Payment rules. ' * 700)
    chunks = chunk_markdown(markdown, 'd', 'v', 'hr', 'Handbook')
    assert chunks == chunk_markdown(markdown, 'd', 'v', 'hr', 'Handbook')
    assert len({c['anchor'] for c in chunks}) == len(chunks)
    for i, chunk in enumerate(chunks):
        assert chunk['ordinal'] == i
        assert chunk['text'] == markdown[chunk['char_start']:chunk['char_end']]
        assert chunk['token_count'] == math.ceil(len(chunk['text'])/4)
        assert 400 <= chunk['token_count'] <= 900
        assert chunk['heading_path']
        assert chunk['anchor'] == '#chunk-' + chunk['chunk_id'][:8]
    assert all(a['char_start'] < b['char_start'] and a['char_end'] < b['char_end'] for a,b in pairwise(chunks))

@pytest.mark.parametrize('mime', ['text/markdown', 'text/html'])
def test_text_content_preserved(mime):
    text = '## Policy\n\n<p>Leave: 28 days.</p>'
    assert parse_file(text.encode(), mime)['markdown'] == text

def test_corrupt_pdf_fails_safely():
    with pytest.raises(PipelineError) as error:
        parse_file(b'not a PDF', 'application/pdf')
    assert error.value.code == 'PARSE_FAILED'

def test_empty_document():
    with pytest.raises(PipelineError) as error:
        parse_file(b' \n ', 'text/markdown')
    assert error.value.code == 'EMPTY_DOCUMENT'

def test_pdf_pages_and_headings():
    import pymupdf
    pdf = pymupdf.open()
    for n in range(3):
        page = pdf.new_page()
        page.insert_text((50,50), 'Section ' + str(n), fontsize=20)
        page.insert_text((50,80), 'A realistic policy paragraph. ' * 8, fontsize=11)
    result = parse_file(pdf.tobytes(), 'application/pdf')
    pdf.close()
    assert result['page_count'] == 3
    assert '<!-- page:3 -->' in result['markdown']
    assert '## Section' in result['markdown']

def test_docx_preserves_heading_and_table():
    from docx import Document
    document = Document()
    document.add_heading('Leave policy', level=2)
    document.add_paragraph('Annual leave is approved by a manager.')
    table = document.add_table(rows=2, cols=2)
    table.cell(0,0).text = 'Role'
    table.cell(0,1).text = 'Days'
    table.cell(1,0).text = 'Employee'
    table.cell(1,1).text = '28'
    buffer = io.BytesIO()
    document.save(buffer)
    result = parse_file(buffer.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    assert '## Leave policy' in result['markdown']
    assert '| Employee | 28 |' in result['markdown']
