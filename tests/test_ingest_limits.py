"""One odd record never blocks the records after it (an IMAP cursor stuck behind one long subject)."""
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database


def test_an_overlong_or_empty_title_is_ingested_not_fatal(tmp_path):
    settings = Settings(data_dir=tmp_path)
    core = Core(Database(settings.database_path), settings)
    long_subject = 'Reminder: ' + 'very long subject ' * 40  # about 700 characters
    items = core.ingest('gmail:school', [
        {'source_id': 'm1:due', 'title': long_subject, 'due_at': '2026-12-20T15:59:00Z', 'review_state': 'needs_analysis'},
        {'source_id': 'm2:due', 'title': '   ', 'due_at': '2026-12-21T15:59:00Z', 'review_state': 'needs_analysis'},
        {'source_id': 'm3:due', 'title': 'Quiz 4', 'due_at': '2026-12-22T15:59:00Z', 'review_state': 'needs_analysis'},
    ])
    assert [len(i['title']) <= 500 for i in items] == [True, True, True]
    assert items[0]['title'].startswith('Reminder: very long subject') and items[0]['title'].endswith('…')
    assert items[1]['title'] == '(无标题)' and items[2]['title'] == 'Quiz 4'
    again = core.ingest('gmail:school', [{'source_id': 'm1:due', 'title': long_subject,
                                          'due_at': '2026-12-20T15:59:00Z', 'review_state': 'needs_analysis'}])
    assert again[0]['version'] == items[0]['version']  # the same record is not a change
