import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from checker.rules import check_sql  # noqa: E402

REPO = Path(__file__).resolve().parents[3]


def rules(sql):
    return [v.rule for v in check_sql(sql)]


def test_existing_migrations_are_clean():
    files = [*REPO.glob("db/platform/migrations/V*.sql"), *REPO.glob("apps/*/db/migrations/V*.sql")]
    assert files
    for path in files:
        assert check_sql(path.read_text()) == [], path.name


def test_rename_column_blocked():
    assert rules("ALTER TABLE players RENAME COLUMN player_name TO display_name;") == ["rename_column"]


def test_change_column_blocked():
    assert "change_column" in rules("ALTER TABLE players CHANGE player_name display_name VARCHAR(64);")


def test_drop_column_blocked_unless_annotated():
    assert rules("ALTER TABLE players DROP COLUMN is_pro;") == ["drop_column"]
    ok = """-- patchday:allow drop_column reason="contract phase: v12 no longer reads is_pro"
    ALTER TABLE players DROP COLUMN is_pro;"""
    assert rules(ok) == []


def test_annotation_needs_a_real_reason():
    assert rules('-- patchday:allow drop_column reason="x"\nALTER TABLE players DROP COLUMN is_pro;') == ["drop_column"]


def test_add_not_null_without_default():
    assert rules("ALTER TABLE players ADD COLUMN region VARCHAR(16) NOT NULL;") == ["add_not_null_without_default"]
    assert rules("ALTER TABLE players ADD COLUMN region VARCHAR(16) NOT NULL DEFAULT 'NA';") == []
    assert rules("ALTER TABLE players ADD COLUMN region VARCHAR(16) NULL;") == []


def test_drop_index_is_fine_but_drop_table_is_not():
    assert rules("ALTER TABLE players DROP INDEX ix_players_due_for_poll;") == []
    assert rules("DROP TABLE lobbies;") == ["drop_table"]


def test_comments_ignored():
    assert rules("-- ALTER TABLE players DROP COLUMN is_pro;\n/* DROP TABLE x; */ SELECT 1;") == []
