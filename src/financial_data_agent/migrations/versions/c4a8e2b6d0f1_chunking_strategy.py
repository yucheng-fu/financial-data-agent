"""chunking strategy

Revision ID: c4a8e2b6d0f1
Revises: 5e8a2f7c1b94
Create Date: 2026-11-08 09:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from financial_data_agent.constants import DEFAULT_CHUNKING_STRATEGY

# revision identifiers, used by Alembic.
revision: str = "c4a8e2b6d0f1"
down_revision: str | Sequence[str] | None = "5e8a2f7c1b94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "document_chunks",
        sa.Column("chunking_strategy", sa.String(length=50), server_default=DEFAULT_CHUNKING_STRATEGY, nullable=False),
    )
    op.drop_constraint("uq_document_chunks_document_id_chunk_index", "document_chunks", type_="unique")
    op.create_unique_constraint(
        "uq_document_chunks_document_strategy_chunk_index",
        "document_chunks",
        ["document_id", "chunking_strategy", "chunk_index"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM document_chunks WHERE chunking_strategy <> 'table_aware'")
    op.drop_constraint("uq_document_chunks_document_strategy_chunk_index", "document_chunks", type_="unique")
    op.create_unique_constraint(
        "uq_document_chunks_document_id_chunk_index", "document_chunks", ["document_id", "chunk_index"]
    )
    op.drop_column("document_chunks", "chunking_strategy")
