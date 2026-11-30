"""Store imported legacy equipment life history separately from work orders."""

from alembic import op
import sqlalchemy as sa


revision = "0056_equipment_legacy_life"
down_revision = "0055_plant_area_merge_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "equipment_legacy_life_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("equipment_id", sa.Integer(), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("resources_required", sa.Text(), nullable=True),
        sa.Column("performed_by", sa.String(length=500), nullable=True),
        sa.Column("observations", sa.Text(), nullable=True),
        sa.Column("source_filename", sa.String(length=255), nullable=False),
        sa.Column("source_sheet", sa.String(length=200), nullable=False),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.Column("source_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["equipment_id"], ["equipment.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.UniqueConstraint(
            "equipment_id", "source_fingerprint", name="uq_equipment_legacy_life_source"
        ),
    )
    op.create_index(
        "ix_equipment_legacy_life_records_equipment_id",
        "equipment_legacy_life_records",
        ["equipment_id"],
    )
    op.create_index(
        "ix_equipment_legacy_life_records_event_date",
        "equipment_legacy_life_records",
        ["event_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_equipment_legacy_life_records_event_date", table_name="equipment_legacy_life_records")
    op.drop_index("ix_equipment_legacy_life_records_equipment_id", table_name="equipment_legacy_life_records")
    op.drop_table("equipment_legacy_life_records")
