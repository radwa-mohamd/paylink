from alembic import context

from app.database import engine

# This file tells Alembic how to connect to the database.
# We reuse the same engine as the app, so the connection details live in one place.


def run_migrations() -> None:
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()