"""Allow the official expiry settlement basis as well as quote freshness."""
from importlib import import_module

revision = '0014_exit_basis_settlement'
down_revision = '0013_exit_basis'


def upgrade():
    import_module('backend.migrations.versions.0013_exit_basis').resize_exit_basis(32)


def downgrade():
    import_module('backend.migrations.versions.0013_exit_basis').resize_exit_basis(16)
