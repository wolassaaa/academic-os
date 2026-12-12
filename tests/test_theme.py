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


def test_sign_in_and_management_use_the_board_palette():
    def tokens(css):
        return dict(re.findall(r'--(desk|paper-0|paper-1|ink-0|rule|seal|display|num):([^;}]+)', css))
    management = tokens((BOARD.parent / 'style.css').read_text(encoding='utf-8'))
    assert management == tokens((BOARD / 'theme.css').read_text(encoding='utf-8'))


def test_board_never_links_to_the_bare_root_for_management():
    # "/" opens the board once an account is connected, so a management link to it would loop back.
    for page in BOARD.glob('*.html'):
        text = page.read_text(encoding='utf-8')
        assert '旧工作台' not in text, page.name
        for link in text.split('<a ')[1:]:
            if 'href="/"' in link.split('>')[0]:
                assert 'mail-login' in link.split('>')[0], page.name
