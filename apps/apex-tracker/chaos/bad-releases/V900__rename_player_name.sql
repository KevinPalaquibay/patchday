-- DEMO ONLY: copy into apps/apex-tracker/db/migrations to see the migration gate block it.
ALTER TABLE players RENAME COLUMN player_name TO display_name;
