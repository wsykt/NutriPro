"""Parse saved OTSL into separate tables; never infer missing cell contents."""
import re

TOKEN = re.compile(r'<(/?)(fcel|ecel|lcel|ucel|xcel|ched|rhed|srow|nl)>')


def parse_document(text):
    blocks, errors = [], []
    table = None
    row, cells, pending = [], [], None
    cursor = 0
    caption = ''

    def paragraph(value, start):
        nonlocal caption
        if value.strip():
            blocks.append({'kind': 'paragraph', 'text': value.strip(), 'start': start})
            lines = [s.strip() for s in value.splitlines() if s.strip()]
            caption = lines[-1] if lines and re.match(r'^表\s*[A-Za-z\d]', lines[-1]) else ''

    def flush_cell(value=''):
        nonlocal pending
        if pending is not None:
            pending['text'] = value.strip()
            row.append(pending['text'])
            cells.append(pending)
            pending = None

    def flush_row():
        nonlocal row, cells
        if row:
            table['rows'].append(row)
            table['cells'].extend(cells)
            row, cells = [], []

    for match in TOKEN.finditer(text):
        gap = text[cursor:match.start()]
        if pending is not None:
            flush_cell(gap)
        elif gap.strip():
            # Text outside cell contents belongs to the document, not a new cell.
            if row:
                errors.append('text_outside_cell_in_row')
                flush_row()
            table = None
            paragraph(gap, cursor)
        if match.group(1):
            cursor = match.end()
            continue
        kind = match.group(2)
        if kind in ('srow', 'nl'):
            if row:
                flush_row()
            cursor = match.end()
            continue
        if table is None:
            table = {'kind': 'table', 'caption': caption, 'rows': [], 'cells': [],
                     'start': match.start()}
            blocks.append(table)
            caption = ''
        item = {'row': len(table['rows']), 'column': len(row), 'kind': kind,
                'text': '', 'start': match.end(), 'merge_direction': None}
        if kind in ('fcel', 'ched', 'rhed'):
            pending = item
        else:
            item['merge_direction'] = {'lcel': 'left', 'ucel': 'up', 'xcel': 'up_left'}.get(kind)
            # Placeholders preserve geometry. No value is copied into a merged slot.
            row.append('')
            cells.append(item)
        cursor = match.end()
    tail = text[cursor:]
    if pending is not None:
        flush_cell(tail)
        errors.append('unterminated_last_row')
    elif tail.strip():
        if row:
            flush_row()
        table = None
        paragraph(tail, cursor)
    if row:
        flush_row()
    return {'blocks': blocks, 'errors': errors, 'review_status': 'pending',
            'activation_allowed': False}
