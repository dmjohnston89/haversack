import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Model, Variant, VariantFile

INBOX_TABLES = {
    "creator",
    "creator_alias",
    "release",
    "category",
    "model",
    "variant",
    "variant_file",
    "suggestion",
    "rule",
    "correction",
    "inbox_batch",
}


@pytest.fixture
def engine(tmp_path):
    return init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))


def test_migration_creates_tables(engine):
    assert INBOX_TABLES <= set(inspect(engine).get_table_names())


def test_variant_file_unique(engine):
    with session_factory(engine)() as session:
        model = Model(name="Behir")
        file = File(hash="h1", size=1, ext="stl", kind="mesh")
        session.add_all([model, file])
        session.flush()
        variant = Variant(model_id=model.id)
        session.add(variant)
        session.flush()
        for _ in range(2):
            session.add(VariantFile(variant_id=variant.id, file_id=file.id))
        with pytest.raises(IntegrityError):
            session.flush()


def test_model_scope_key_index(engine):
    indexes = inspect(engine).get_indexes("model")
    assert any(ix["column_names"] == ["scope_key"] for ix in indexes)


def test_model_status_index(engine):
    assert any(ix["column_names"] == ["status"] for ix in inspect(engine).get_indexes("model"))


def test_pinned_fields_default_empty(engine):
    with session_factory(engine)() as session:
        model = Model(name="Behir")
        session.add(model)
        session.commit()
        session.refresh(model)
        assert model.pinned_fields == []
        assert model.status == "candidate"
