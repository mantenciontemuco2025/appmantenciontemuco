"""Add reversible section unifications."""

from alembic import op
import sqlalchemy as sa


revision = "0057_section_merge_history"
down_revision = "0056_equipment_legacy_life"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("areas", sa.Column("merged_into_area_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_areas_merged_into_area_id_areas",
        "areas", "areas", ["merged_into_area_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_areas_merged_into_area_id", "areas", ["merged_into_area_id"])
    op.create_table(
        "section_merge_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("canonical_section_id", sa.Integer(), nullable=False),
        sa.Column("canonical_section_name", sa.String(200), nullable=False),
        sa.Column("source_section_ids", sa.JSON(), nullable=False),
        sa.Column("source_section_names", sa.JSON(), nullable=False),
        sa.Column("equipment_moved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("work_orders_moved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("maintenance_records_moved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("supervisor_assignments_moved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reverted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["canonical_section_id"], ["areas.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["reverted_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_section_merge_history_canonical_section_id", "section_merge_history", ["canonical_section_id"])
    op.create_index("ix_section_merge_history_status_created", "section_merge_history", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_section_merge_history_status_created", table_name="section_merge_history")
    op.drop_index("ix_section_merge_history_canonical_section_id", table_name="section_merge_history")
    op.drop_table("section_merge_history")
    op.drop_index("ix_areas_merged_into_area_id", table_name="areas")
    op.drop_constraint("fk_areas_merged_into_area_id_areas", "areas", type_="foreignkey")
    op.drop_column("areas", "merged_into_area_id")
