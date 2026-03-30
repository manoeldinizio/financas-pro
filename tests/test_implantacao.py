"""
Test suite for initial setup (implantação) integration flows.

Tests:
- Creating implantação record
- Setting initial account balances via snapshot
- Setting initial card utilization via snapshot
- Step-by-step implantação workflow (etapas)
- Implantação data consistency
- Updating implantação after initial setup
"""

import pytest
from datetime import date
from tests.conftest import get_test_db


@pytest.fixture
def setup_implantacao(db, sample_user, sample_contas, sample_cartoes):
    """Setup implantação scenario."""
    uid = sample_user["id"]
    data_base = "2024-01-01"

    # Create implantação record
    db.execute(
        """INSERT INTO implantacao_inicial 
        (usuario_id, data_base, conta_principal_id)
        VALUES (?, ?, ?)""",
        (uid, data_base, sample_contas[0]["id"])
    )
    db.commit()

    return {
        "uid": uid,
        "data_base": data_base,
        "contas": sample_contas,
        "cartoes": sample_cartoes,
    }


@pytest.mark.integration
def test_criar_implantacao_inicial(db, sample_user, sample_contas):
    """Test creating the initial implantação record."""
    uid = sample_user["id"]
    data_base = "2024-01-01"

    db.execute(
        """INSERT INTO implantacao_inicial 
        (usuario_id, data_base, conta_principal_id)
        VALUES (?, ?, ?)""",
        (uid, data_base, sample_contas[0]["id"])
    )
    db.commit()

    impl = db.execute(
        "SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)
    ).fetchone()

    assert impl is not None
    assert impl["data_base"] == "2024-01-01"
    assert impl["conta_principal_id"] == sample_contas[0]["id"]
    assert impl["etapa_contas_concluida"] == 0
    assert impl["revisao_concluida"] == 0


@pytest.mark.integration
def test_implantacao_snapshot_contas(db, setup_implantacao):
    """Test creating account snapshots during implantação."""
    uid = setup_implantacao["uid"]
    data_base = setup_implantacao["data_base"]
    contas = setup_implantacao["contas"]

    # Create snapshots for each account
    for conta in contas:
        db.execute(
            """INSERT INTO implantacao_contas_snapshot 
            (usuario_id, conta_id, conta_nome, data_base, saldo_inicial, saldo_disponivel, is_principal)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (uid, conta["id"], conta["nome"], data_base, conta["saldo_inicial"],
             conta["saldo_atual"], 1 if conta == contas[0] else 0)
        )
    db.commit()

    snapshots = db.execute(
        "SELECT * FROM implantacao_contas_snapshot WHERE usuario_id = ? ORDER BY conta_id",
        (uid,)
    ).fetchall()

    assert len(snapshots) == 2
    assert snapshots[0]["conta_nome"] == "Conta Corrente"
    assert snapshots[0]["saldo_inicial"] == 100000  # R$ 1000 in cents
    assert snapshots[0]["is_principal"] == 1
    assert snapshots[1]["conta_nome"] == "Poupança"
    assert snapshots[1]["saldo_inicial"] == 500000  # R$ 5000 in cents
    assert snapshots[1]["is_principal"] == 0


@pytest.mark.integration
def test_implantacao_snapshot_cartoes(db, setup_implantacao):
    """Test creating card snapshots during implantação."""
    uid = setup_implantacao["uid"]
    data_base = setup_implantacao["data_base"]
    cartoes = setup_implantacao["cartoes"]
    contas = setup_implantacao["contas"]

    for ca in cartoes:
        db.execute(
            """INSERT INTO implantacao_cartoes_snapshot 
            (usuario_id, cartao_id, cartao_nome, conta_id, conta_nome, data_base,
             mes_fatura_aberta, limite_total, limite_utilizado, fatura_aberta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, ca["id"], ca["nome"], contas[0]["id"], contas[0]["nome"],
             data_base, "2024-01", ca["limite"], 150000, 100000)
        )
    db.commit()

    snapshots = db.execute(
        "SELECT * FROM implantacao_cartoes_snapshot WHERE usuario_id = ?", (uid,)
    ).fetchall()

    assert len(snapshots) == 1
    assert snapshots[0]["cartao_nome"] == "Visa Gold"
    assert snapshots[0]["limite_total"] == 500000
    assert snapshots[0]["limite_utilizado"] == 150000
    assert snapshots[0]["fatura_aberta"] == 100000
    assert snapshots[0]["mes_fatura_aberta"] == "2024-01"


@pytest.mark.integration
def test_implantacao_etapas_workflow(db, setup_implantacao):
    """Test step-by-step implantação workflow."""
    uid = setup_implantacao["uid"]

    # Step 1: Mark contas as completed
    db.execute(
        "UPDATE implantacao_inicial SET etapa_contas_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    impl = db.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    assert impl["etapa_contas_concluida"] == 1
    assert impl["etapa_cartoes_concluida"] == 0

    # Step 2: Mark cartoes as completed
    db.execute(
        "UPDATE implantacao_inicial SET etapa_cartoes_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    impl = db.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    assert impl["etapa_cartoes_concluida"] == 1

    # Step 3: Mark recorrencias as completed
    db.execute(
        "UPDATE implantacao_inicial SET etapa_recorrencias_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    # Step 4: Mark contratos as completed
    db.execute(
        "UPDATE implantacao_inicial SET etapa_contratos_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    # Step 5: Mark patrimonio as completed
    db.execute(
        "UPDATE implantacao_inicial SET etapa_patrimonio_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    # Final: Mark review as completed
    db.execute(
        "UPDATE implantacao_inicial SET revisao_concluida = 1, updated_at = datetime('now') WHERE usuario_id = ?",
        (uid,)
    )
    db.commit()

    impl = db.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    assert impl["etapa_contas_concluida"] == 1
    assert impl["etapa_cartoes_concluida"] == 1
    assert impl["etapa_recorrencias_concluida"] == 1
    assert impl["etapa_contratos_concluida"] == 1
    assert impl["etapa_patrimonio_concluida"] == 1
    assert impl["revisao_concluida"] == 1


@pytest.mark.integration
def test_implantacao_unica_por_usuario(db, sample_user, sample_contas):
    """Test that only one implantação record can exist per user."""
    uid = sample_user["id"]

    db.execute(
        """INSERT INTO implantacao_inicial (usuario_id, data_base) VALUES (?, ?)""",
        (uid, "2024-01-01")
    )
    db.commit()

    # Second insert should fail (PRIMARY KEY is usuario_id)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO implantacao_inicial (usuario_id, data_base) VALUES (?, ?)""",
            (uid, "2024-02-01")
        )


@pytest.mark.integration
def test_implantacao_snapshot_conta_unica(db, sample_user, sample_contas):
    """Test UNIQUE constraint on implantacao_contas_snapshot (usuario_id, conta_id)."""
    uid = sample_user["id"]
    conta = sample_contas[0]

    db.execute(
        """INSERT INTO implantacao_contas_snapshot 
        (usuario_id, conta_id, conta_nome, data_base, saldo_inicial)
        VALUES (?, ?, ?, ?, ?)""",
        (uid, conta["id"], conta["nome"], "2024-01-01", 100000)
    )
    db.commit()

    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO implantacao_contas_snapshot 
            (usuario_id, conta_id, conta_nome, data_base, saldo_inicial)
            VALUES (?, ?, ?, ?, ?)""",
            (uid, conta["id"], conta["nome"], "2024-02-01", 200000)
        )


@pytest.mark.integration
def test_implantacao_atualizar_snapshot_cartao(db, setup_implantacao):
    """Test updating card snapshot (e.g., after paying fatura)."""
    uid = setup_implantacao["uid"]
    cartoes = setup_implantacao["cartoes"]
    contas = setup_implantacao["contas"]
    data_base = setup_implantacao["data_base"]

    # Create initial snapshot
    db.execute(
        """INSERT INTO implantacao_cartoes_snapshot 
        (usuario_id, cartao_id, cartao_nome, conta_id, conta_nome, data_base,
         limite_total, limite_utilizado, fatura_aberta)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (uid, cartoes[0]["id"], cartoes[0]["nome"],
         contas[0]["id"], contas[0]["nome"], data_base,
         500000, 150000, 100000)
    )
    db.commit()

    # After paying fatura, update snapshot
    db.execute(
        """UPDATE implantacao_cartoes_snapshot 
        SET fatura_aberta = 0, limite_utilizado = limite_utilizado - 100000,
            created_at = datetime('now')
        WHERE usuario_id = ? AND cartao_id = ?""",
        (uid, cartoes[0]["id"])
    )
    db.commit()

    snapshot = db.execute(
        "SELECT * FROM implantacao_cartoes_snapshot WHERE usuario_id = ? AND cartao_id = ?",
        (uid, cartoes[0]["id"])
    ).fetchone()

    assert snapshot["fatura_aberta"] == 0
    assert snapshot["limite_utilizado"] == 50000  # 150000 - 100000


@pytest.mark.integration
def test_implantacao_consistencia_saldos(db, setup_implantacao):
    """Test that implantação snapshots are consistent with actual account data."""
    uid = setup_implantacao["uid"]
    contas = setup_implantacao["contas"]
    data_base = setup_implantacao["data_base"]

    # Create snapshots
    for conta in contas:
        db.execute(
            """INSERT INTO implantacao_contas_snapshot 
            (usuario_id, conta_id, conta_nome, data_base, saldo_inicial, saldo_disponivel)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (uid, conta["id"], conta["nome"], data_base,
             conta["saldo_inicial"], conta["saldo_atual"])
        )
    db.commit()

    # Verify consistency: snapshot saldo should match actual saldo at implantação time
    for conta in contas:
        snapshot = db.execute(
            "SELECT * FROM implantacao_contas_snapshot WHERE usuario_id = ? AND conta_id = ?",
            (uid, conta["id"])
        ).fetchone()
        actual = db.execute(
            "SELECT saldo_atual FROM contas WHERE id = ?", (conta["id"],)
        ).fetchone()

        assert snapshot["saldo_disponivel"] == actual["saldo_atual"]


@pytest.mark.integration
def test_implantacao_delete_cascata_usuario(db):
    """Test that deleting a user cascades to implantação data."""
    from werkzeug.security import generate_password_hash

    # Create user
    cursor = db.execute(
        "INSERT INTO usuarios (nome, email, senha, ativo) VALUES (?, ?, ?, 1)",
        ("Temp User", "temp@test.com", generate_password_hash("TempPass123!"))
    )
    db.commit()
    uid = cursor.lastrowid

    # Create implantação
    db.execute(
        "INSERT INTO implantacao_inicial (usuario_id, data_base) VALUES (?, ?)",
        (uid, "2024-01-01")
    )
    db.commit()

    assert db.execute(
        "SELECT 1 FROM implantacao_inicial WHERE usuario_id = ?", (uid,)
    ).fetchone() is not None

    # Delete user — should cascade
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("DELETE FROM usuarios WHERE id = ?", (uid,))
    db.commit()

    assert db.execute(
        "SELECT 1 FROM implantacao_inicial WHERE usuario_id = ?", (uid,)
    ).fetchone() is None
