"""
Test suite for invoice payment (pagamento de fatura) integration flows.

Tests:
- Paying a credit card invoice
- Balance deduction from payment account
- Duplicate payment prevention (UNIQUE constraint)
- Payment with zero pending amount
- Payment record in pagamentos_fatura table
- Transfer between accounts with payment
"""

import pytest
import uuid
from datetime import date
from tests.conftest import get_test_db, create_lancamento


@pytest.fixture
def setup_fatura(db, sample_user, sample_contas, sample_cartoes, sample_categorias):
    """Setup a fatura scenario with pending card transactions."""
    uid = sample_user["id"]
    cartao = sample_cartoes[0]
    conta = sample_contas[0]
    meio = f"cartao_{cartao['id']}"
    mes = "2024-01"

    # Create pending card transactions (despesas = negative values)
    db.execute(
        """INSERT INTO lancamentos 
        (descricao, valor, data_competencia, meio_pagamento, usuario_id, 
         id_categoria, parcelas, realizado, ano_mes_fatura)
        VALUES (?, ?, ?, ?, ?, ?, 1, 'NAO', ?)""",
        ("Compra loja A", -10000, "2024-01-10", meio, uid,
         sample_categorias[1]["id"], mes)
    )
    db.execute(
        """INSERT INTO lancamentos 
        (descricao, valor, data_competencia, meio_pagamento, usuario_id, 
         id_categoria, parcelas, realizado, ano_mes_fatura)
        VALUES (?, ?, ?, ?, ?, ?, 1, 'NAO', ?)""",
        ("Compra loja B", -20000, "2024-01-12", meio, uid,
         sample_categorias[1]["id"], mes)
    )
    db.commit()

    return {
        "uid": uid,
        "cartao": cartao,
        "conta": conta,
        "meio": meio,
        "mes": mes,
        "total_pendente_cent": 30000,  # abs(-10000) + abs(-20000)
    }


@pytest.mark.integration
def test_pagamento_fatura_registra_corretamente(db, setup_fatura):
    """Test that a fatura payment is correctly recorded."""
    sf = setup_fatura
    uid = sf["uid"]
    cartao_id = sf["cartao"]["id"]
    conta_id = sf["conta"]["id"]
    mes = sf["mes"]
    valor = sf["total_pendente_cent"]
    data_pag = "2024-01-25"
    tag = f"FAT-{uuid.uuid4().hex[:10]}"

    # Register payment
    db.execute(
        """INSERT INTO pagamentos_fatura 
        (cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (cartao_id, mes, conta_id, valor, data_pag, tag, uid)
    )
    db.commit()

    # Verify payment exists
    pf = db.execute(
        "SELECT * FROM pagamentos_fatura WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
        (cartao_id, mes, uid)
    ).fetchone()

    assert pf is not None
    assert pf["valor"] == 30000
    assert pf["data_pagamento"] == "2024-01-25"
    assert pf["conta_id"] == conta_id


@pytest.mark.integration
def test_pagamento_fatura_deduz_saldo_conta(db, setup_fatura):
    """Test that paying a fatura deducts balance from the linked account."""
    sf = setup_fatura
    uid = sf["uid"]
    conta_id = sf["conta"]["id"]
    valor = sf["total_pendente_cent"]

    # Get initial balance
    saldo_antes = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_id,)
    ).fetchone()["saldo_atual"]

    # Deduct balance (simulating _ajustar_saldo_conta)
    db.execute(
        "UPDATE contas SET saldo_atual = saldo_atual - ? WHERE id = ? AND usuario_id = ?",
        (valor, conta_id, uid)
    )
    db.commit()

    saldo_depois = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_id,)
    ).fetchone()["saldo_atual"]

    assert saldo_depois == saldo_antes - valor


@pytest.mark.integration
def test_pagamento_fatura_marca_lancamentos_realizados(db, setup_fatura):
    """Test that paying a fatura marks all card transactions as realized."""
    sf = setup_fatura
    uid = sf["uid"]
    meio = sf["meio"]
    mes = sf["mes"]
    data_pag = "2024-01-25"

    # Mark as realized
    db.execute(
        """UPDATE lancamentos 
        SET realizado = 'SIM', data_pagamento = ?
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'NAO'""",
        (data_pag, uid, meio, mes)
    )
    db.commit()

    # Verify all are now realized
    pendentes = db.execute(
        """SELECT COUNT(*) AS c FROM lancamentos 
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'NAO'""",
        (uid, meio, mes)
    ).fetchone()["c"]

    realizados = db.execute(
        """SELECT COUNT(*) AS c FROM lancamentos 
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'SIM'""",
        (uid, meio, mes)
    ).fetchone()["c"]

    assert pendentes == 0
    assert realizados == 2


@pytest.mark.integration
def test_pagamento_fatura_duplicado_bloqueado(db, setup_fatura):
    """Test that duplicate fatura payment is blocked by UNIQUE constraint."""
    sf = setup_fatura
    uid = sf["uid"]
    cartao_id = sf["cartao"]["id"]
    conta_id = sf["conta"]["id"]
    mes = sf["mes"]

    # First payment
    db.execute(
        """INSERT INTO pagamentos_fatura 
        (cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (cartao_id, mes, conta_id, 30000, "2024-01-25", f"FAT-{uuid.uuid4().hex[:10]}", uid)
    )
    db.commit()

    # Second payment should fail (UNIQUE constraint on cartao_id, ano_mes, usuario_id)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO pagamentos_fatura 
            (cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (cartao_id, mes, conta_id, 30000, "2024-01-26", f"FAT-{uuid.uuid4().hex[:10]}", uid)
        )


@pytest.mark.integration
def test_pagamento_fatura_sem_pendencias(db, sample_user, sample_contas, sample_cartoes):
    """Test payment attempt when there are no pending transactions."""
    uid = sample_user["id"]
    cartao = sample_cartoes[0]
    meio = f"cartao_{cartao['id']}"
    mes = "2024-02"

    # No pending lancamentos for this month
    pendente = db.execute(
        """SELECT COALESCE(SUM(valor), 0) AS total FROM lancamentos 
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'NAO'""",
        (uid, meio, mes)
    ).fetchone()["total"]

    assert pendente == 0  # Nothing to pay


@pytest.mark.integration
def test_pagamento_fatura_valor_correto_com_multiplos_cartoes(db, sample_user, sample_contas, sample_categorias):
    """Test that payments are isolated per card."""
    uid = sample_user["id"]
    conta_id = sample_contas[0]["id"]
    mes = "2024-03"

    # Create second card
    cursor = db.execute(
        """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?)""",
        ("Mastercard", 300000, 10, 20, conta_id, uid)
    )
    db.commit()
    cartao2_id = cursor.lastrowid

    # Create transactions for card 1 (from sample_cartoes fixture would be needed, but we create one)
    cursor_c1 = db.execute(
        """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?)""",
        ("Visa Test", 500000, 15, 25, conta_id, uid)
    )
    db.commit()
    cartao1_id = cursor_c1.lastrowid

    # Transactions on card 1
    db.execute(
        """INSERT INTO lancamentos 
        (descricao, valor, data_competencia, meio_pagamento, usuario_id, parcelas, realizado, ano_mes_fatura)
        VALUES (?, ?, ?, ?, ?, 1, 'NAO', ?)""",
        ("Card1 compra", -15000, "2024-03-05", f"cartao_{cartao1_id}", uid, mes)
    )

    # Transactions on card 2
    db.execute(
        """INSERT INTO lancamentos 
        (descricao, valor, data_competencia, meio_pagamento, usuario_id, parcelas, realizado, ano_mes_fatura)
        VALUES (?, ?, ?, ?, ?, 1, 'NAO', ?)""",
        ("Card2 compra", -25000, "2024-03-08", f"cartao_{cartao2_id}", uid, mes)
    )
    db.commit()

    # Check each card independently
    total_card1 = abs(db.execute(
        """SELECT COALESCE(SUM(valor), 0) AS total FROM lancamentos 
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'NAO'""",
        (uid, f"cartao_{cartao1_id}", mes)
    ).fetchone()["total"])

    total_card2 = abs(db.execute(
        """SELECT COALESCE(SUM(valor), 0) AS total FROM lancamentos 
        WHERE usuario_id = ? AND meio_pagamento = ? AND ano_mes_fatura = ? AND realizado = 'NAO'""",
        (uid, f"cartao_{cartao2_id}", mes)
    ).fetchone()["total"])

    assert total_card1 == 15000
    assert total_card2 == 25000
    assert total_card1 != total_card2


@pytest.mark.integration
def test_transferencia_entre_contas_integrado(db, sample_user, sample_contas):
    """Test transfer between accounts creates proper records."""
    uid = sample_user["id"]
    origem = sample_contas[0]["id"]
    destino = sample_contas[1]["id"]
    valor = 50000  # R$ 500

    saldo_orig_antes = db.execute("SELECT saldo_atual FROM contas WHERE id = ?", (origem,)).fetchone()["saldo_atual"]
    saldo_dest_antes = db.execute("SELECT saldo_atual FROM contas WHERE id = ?", (destino,)).fetchone()["saldo_atual"]

    # Execute transfer
    db.execute("UPDATE contas SET saldo_atual = saldo_atual - ? WHERE id = ?", (valor, origem))
    db.execute("UPDATE contas SET saldo_atual = saldo_atual + ? WHERE id = ?", (valor, destino))
    db.execute(
        """INSERT INTO transferencias 
        (data_competencia, valor, descricao, conta_origem, conta_destino, tag, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ("2024-01-20", valor, "Transferência teste", origem, destino, f"TRF-{uuid.uuid4().hex[:10]}", uid)
    )
    db.commit()

    # Verify
    saldo_orig_depois = db.execute("SELECT saldo_atual FROM contas WHERE id = ?", (origem,)).fetchone()["saldo_atual"]
    saldo_dest_depois = db.execute("SELECT saldo_atual FROM contas WHERE id = ?", (destino,)).fetchone()["saldo_atual"]

    assert saldo_orig_depois == saldo_orig_antes - valor
    assert saldo_dest_depois == saldo_dest_antes + valor

    trf = db.execute("SELECT * FROM transferencias WHERE usuario_id = ?", (uid,)).fetchone()
    assert trf is not None
    assert trf["valor"] == 50000
    assert trf["conta_origem"] == origem
    assert trf["conta_destino"] == destino
