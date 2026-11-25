"""Creates all tables in Postgres from the SQLAlchemy models. Run once per fresh DB."""

from app import models  # noqa: F401  (imported for side effect: registers models on Base)
from app.db import Base, engine


def main() -> None:
    Base.metadata.create_all(bind=engine)
    print("Tables created.")


if __name__ == "__main__":
    main()
