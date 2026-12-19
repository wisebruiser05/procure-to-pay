#!/bin/sh
# create_test_database.sh - runs once, the first time the database container starts with an empty
# data volume. It adds a second, separate database "procure_to_pay_test" that the automated tests wipe and rebuild,
# so running the tests never touches the demo data. The owner is whatever user .env chose.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -c "CREATE DATABASE procure_to_pay_test OWNER \"$POSTGRES_USER\";"
