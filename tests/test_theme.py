"""The "ink & seal" theme only works when it is the last stylesheet on every board page."""
import re
from pathlib import Path

BOARD = Path(__file__).resolve().parents[1] / 'src' / 'academic_os' / 'web' / 'board'


def test_every_board_page_loads_theme_last():
    pages = sorted(BOARD.glob('*.html'))
    assert pages
    for page in pages:
        sheets = re.findall(r'<link[^>]+href="([^"]+\.css)"', page.read_text(encoding='utf-8'))
        if sheets:
            assert sheets[-1] == 'theme.css', page.name


def test_theme_changes_look_not_layout():
    css = (BOARD / 'theme.css').read_text(encoding='utf-8')
    for banned in ('display:none', 'grid-template-columns', 'position:fixed'):
        assert banned not in css, banned
