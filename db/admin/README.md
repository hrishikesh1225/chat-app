# Admin scripts

They run inside the `db` container, which has superuser access through its local socket. The backend never holds the superuser password.

- `add-batch.sh`: adds the demo's new listening records, once
- `attach-dataset.sh <name> < dump.sql`: attaches a PostgreSQL dump; `attach-dataset.sh pagila` loads the bundled example
