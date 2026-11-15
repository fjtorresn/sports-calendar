"""sport alone is not a subscription

Hand-written: autogenerate doesn't compare CHECK constraints.

Revision ID: 5fbb72b3d290
Revises: 1c1451b55b93
Create Date: 2026-11-15 13:36:42.468007

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '5fbb72b3d290'
down_revision: Union[str, None] = '1c1451b55b93'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_CHECK = "competition_id IS NOT NULL OR competitor_id IS NOT NULL OR nation_id IS NOT NULL"
OLD_CHECK = "sport_id IS NOT NULL OR " + NEW_CHECK


def upgrade() -> None:
    # Existing sport-only subscriptions would violate the new constraint. A sport with a
    # single competition (Formula 1) keeps its events by following that competition;
    # any other sport-only subscription is deleted.
    op.execute(
        """
        UPDATE subscriptions s
        SET competition_id = (SELECT c.id FROM competitions c WHERE c.sport_id = s.sport_id)
        WHERE s.competition_id IS NULL AND s.competitor_id IS NULL AND s.nation_id IS NULL
          AND (SELECT count(*) FROM competitions c WHERE c.sport_id = s.sport_id) = 1
        """
    )
    op.execute(
        "DELETE FROM subscriptions "
        "WHERE competition_id IS NULL AND competitor_id IS NULL AND nation_id IS NULL"
    )
    op.drop_constraint(op.f("ck_subscriptions_at_least_one_filter"), "subscriptions", type_="check")
    op.create_check_constraint(op.f("ck_subscriptions_at_least_one_filter"), "subscriptions", NEW_CHECK)


def downgrade() -> None:
    # Looser constraint: every row that satisfies the new one satisfies the old one too.
    op.drop_constraint(op.f("ck_subscriptions_at_least_one_filter"), "subscriptions", type_="check")
    op.create_check_constraint(op.f("ck_subscriptions_at_least_one_filter"), "subscriptions", OLD_CHECK)
