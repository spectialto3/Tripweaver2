from alembic import context
from sqlalchemy import create_engine
from sqlmodel import SQLModel

from app.config import get_settings
from app.db import models as legacy_models
from app.persistence.models import Base
from app.persistence.session_schema import session_metadata

config = context.config
url = get_settings().database_url
target_metadata = [SQLModel.metadata, Base.metadata, session_metadata()]

if context.is_offline_mode():
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with create_engine(url).connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
