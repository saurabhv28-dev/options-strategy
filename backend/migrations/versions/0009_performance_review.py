"""M9 performance review: daily hindsight reports, their findings and the user's decisions. Additive only."""
from alembic import op
from backend.review_storage import REVIEW_TABLES

revision = '0009_performance_review'
down_revision = '0008_paper_account'


def upgrade():
    for table in REVIEW_TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(REVIEW_TABLES):
        table.drop(op.get_bind(), checkfirst=True)
