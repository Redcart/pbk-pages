from scripts.scrub_dbt_docs import leaks, scrub


def test_project_id_and_number_are_replaced():
    text = '{"database": "pbk-dev-1234", "n": "556880639387"}'
    cleaned = scrub(text, ["pbk-dev-1234", "556880639387"])
    assert leaks(cleaned, ["pbk-dev-1234", "556880639387"]) == []
    assert cleaned.count("<project-id>") == 2


def test_local_paths_and_emails_are_removed():
    text = '{"root_path": "/Users/someone/work/pbk-dbt", "sa": "a@b.iam.gserviceaccount.com"}'
    cleaned = scrub(text, [])
    assert "someone" not in cleaned
    assert "<email>" in cleaned


def test_leaks_reports_remaining_identifiers():
    assert leaks("still pbk-dev-1234 here", ["pbk-dev-1234"]) == ["pbk-dev-1234"]
