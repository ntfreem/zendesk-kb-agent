#!/bin/bash
# Local PostgreSQL 15 + pgvector for the preview sandbox (idempotent). Production uses your ParadeDB.
set -e
PGBIN=/usr/lib/postgresql/15/bin
DATA=/app/pgdata
if [ ! -x "$PGBIN/postgres" ]; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq postgresql postgresql-server-dev-15 build-essential
fi
if [ ! -f /usr/share/postgresql/15/extension/vector.control ]; then
  cd /app/scripts/vendor
  [ -d pgvector ] || git clone -q --depth 1 --branch v0.8.0 https://github.com/pgvector/pgvector.git
  cd pgvector && make -s OPTFLAGS="" && sudo make -s install
fi
sudo mkdir -p $DATA && sudo chown -R postgres:postgres $DATA && sudo chmod 700 $DATA
if [ ! -f $DATA/PG_VERSION ]; then
  sudo -u postgres $PGBIN/initdb -D $DATA -A trust -U postgres >/dev/null
fi
if ! sudo -u postgres $PGBIN/pg_ctl -D $DATA status >/dev/null 2>&1; then
  sudo -u postgres $PGBIN/pg_ctl -D $DATA -l /tmp/postgres.log -o "-p 5432 -k /tmp" start
fi
sleep 2
sudo -u postgres psql -h /tmp -p 5432 -tc "SELECT 1 FROM pg_database WHERE datname='bridgebot_kb'" | grep -q 1 || \
  sudo -u postgres psql -h /tmp -p 5432 -c "CREATE DATABASE bridgebot_kb"
echo "local postgres ready"
