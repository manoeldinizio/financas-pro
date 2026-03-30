"""
Test suite for database schema completeness and integrity.

Verifies that all tables required by production code exist in the test schema
and that critical columns are present.
"""

import pytest
from tests.conftest import get_test_db


# All tables that must exist for the application to work
REQUIRED_TABLES = [
    'usuarios', 'casas', 'contas', 'cartoes', 'categorias', 'subcategorias',
    'lancamentos', 'recorrentes', 'recorrentes_execucoes', 'configuracoes',
    'metas', 'audit_log', 'senha_tokens', 'usuario_2fa',
    'pagamentos_fatura', 'transferencias',
    'implantacao_inicial', 'implantacao_contas_snapshot', 'implantacao_cartoes_snapshot',
    'orcamentos', 'patrimonio', 'patrimonio_snapshots',
    'envelopes', 'envelope_alocacoes',
    'notificacoes', 'importacoes', 'extrato_itens',
    'regras_categorizacao', 'score_historico', 'push_subscriptions',
]


@pytest.mark.unit
class TestSchemaCompletude:
    """Verifica que o schema de teste contém todas as tabelas e colunas necessárias."""

    def test_all_required_tables_exist(self, db):
        """Test that all required tables exist in the test database."""
        existing = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = [t for t in REQUIRED_TABLES if t not in existing]
        assert missing == [], f"Tabelas ausentes no schema de teste: {missing}"

    def test_lancamentos_has_critical_columns(self, db):
        """Test that lancamentos table has all critical columns."""
        cols = {r[1] for r in db.execute("PRAGMA table_info(lancamentos)").fetchall()}
        required_cols = {
            'id', 'valor', 'descricao', 'data_competencia', 'id_categoria',
            'id_subcategoria', 'meio_pagamento', 'ano_mes_fatura', 'ano_mes_ciclo',
            'usuario_id', 'casa_id', 'compartilhada', 'parcelas', 'vencimento',
            'data_pagamento', 'realizado', 'grupo_parcelas', 'parcela_atual',
            'parcelas_total', 'fingerprint', 'cliente_fornecedor', 'notas',
            'tags', 'recorrente', 'periodicidade',
        }
        missing = required_cols - cols
        assert missing == set(), f"Colunas ausentes em lancamentos: {missing}"

    def test_recorrentes_has_frequency_columns(self, db):
        """Test that recorrentes table has frequency-related columns."""
        cols = {r[1] for r in db.execute("PRAGMA table_info(recorrentes)").fetchall()}
        required = {'debito_automatico', 'frequencia', 'mes_vencimento', 'dia_semana'}
        missing = required - cols
        assert missing == set(), f"Colunas de frequência ausentes em recorrentes: {missing}"

    def test_cartoes_has_ativo_column(self, db):
        """Test that cartoes table has 'ativo' column."""
        cols = {r[1] for r in db.execute("PRAGMA table_info(cartoes)").fetchall()}
        assert 'ativo' in cols, "Coluna 'ativo' ausente em cartoes"

    def test_configuracoes_has_tema_cor(self, db):
        """Test that configuracoes table has 'tema_cor' column (not 'tema')."""
        cols = {r[1] for r in db.execute("PRAGMA table_info(configuracoes)").fetchall()}
        assert 'tema_cor' in cols, "Coluna 'tema_cor' ausente em configuracoes"
        assert 'moeda_padrao' in cols, "Coluna 'moeda_padrao' ausente em configuracoes"

    def test_senha_tokens_uses_expira_em(self, db):
        """Test that senha_tokens uses 'expira_em' (not 'expiracao')."""
        cols = {r[1] for r in db.execute("PRAGMA table_info(senha_tokens)").fetchall()}
        assert 'expira_em' in cols, "Coluna 'expira_em' ausente em senha_tokens"
        assert 'expiracao' not in cols, "Coluna legada 'expiracao' ainda existe em senha_tokens"

    def test_recorrentes_execucoes_unique_constraint(self, db, sample_user):
        """Test that recorrentes_execucoes has UNIQUE constraint on (recorrente_id, ano_mes, usuario_id)."""
        uid = sample_user["id"]
        # Setup: create a recorrente and lancamento
        db.execute(
            "INSERT INTO recorrentes (descricao, valor, dia_vencimento, meio_pagamento, usuario_id) VALUES (?, ?, ?, ?, ?)",
            ("Teste", 10000, 5, "Dinheiro", uid)
        )
        db.execute(
            "INSERT INTO lancamentos (descricao, valor, data_competencia, meio_pagamento, usuario_id, parcelas) VALUES (?, ?, ?, ?, ?, 1)",
            ("Teste Rec", 10000, "2024-01-05", "Dinheiro", uid)
        )
        db.commit()

        rec_id = db.execute("SELECT id FROM recorrentes WHERE usuario_id = ?", (uid,)).fetchone()[0]
        lanc_id = db.execute("SELECT id FROM lancamentos WHERE usuario_id = ?", (uid,)).fetchone()[0]

        # First insert should succeed
        db.execute(
            "INSERT INTO recorrentes_execucoes (recorrente_id, ano_mes, lancamento_id, usuario_id) VALUES (?, ?, ?, ?)",
            (rec_id, "2024-01", lanc_id, uid)
        )
        db.commit()

        # Duplicate should fail
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO recorrentes_execucoes (recorrente_id, ano_mes, lancamento_id, usuario_id) VALUES (?, ?, ?, ?)",
                (rec_id, "2024-01", lanc_id, uid)
            )

    def test_orcamentos_unique_constraint(self, db, sample_user, sample_categorias):
        """Test orcamentos UNIQUE constraint works.
        
        Note: SQLite treats NULLs as distinct in UNIQUE constraints,
        so we must specify id_subcategoria explicitly to test the constraint.
        """
        uid = sample_user["id"]
        cat_id = sample_categorias[1]["id"]

        # Create a subcategory for proper UNIQUE testing
        db.execute(
            "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
            ("Supermercado", cat_id, uid)
        )
        db.commit()
        sub_id = db.execute("SELECT id FROM subcategorias WHERE nome = 'Supermercado' AND id_categoria = ?", (cat_id,)).fetchone()[0]

        db.execute(
            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, ?, ?)",
            (uid, "2024-01", cat_id, sub_id, 50000)
        )
        db.commit()

        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, ?, ?)",
                (uid, "2024-01", cat_id, sub_id, 30000)
            )

    def test_patrimonio_snapshots_unique_constraint(self, db, sample_user):
        """Test patrimonio_snapshots UNIQUE constraint on (usuario_id, ano_mes)."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO patrimonio_snapshots (usuario_id, ano_mes, total_ativos, total_passivos, patrimonio_liquido, total_fixa, total_variavel, pct_variavel) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (uid, "2024-01", 100000, 50000, 50000, 80000, 20000, 20.0)
        )
        db.commit()

        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO patrimonio_snapshots (usuario_id, ano_mes, total_ativos, total_passivos, patrimonio_liquido, total_fixa, total_variavel, pct_variavel) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, "2024-01", 200000, 60000, 140000, 150000, 50000, 25.0)
            )
