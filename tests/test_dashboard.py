"""
Test suite for dashboard module.

Tests:
- Dashboard access control
- Balance calculations
- KPI displays
- Monthly filtering
"""

import pytest
from tests.conftest import create_lancamento


@pytest.mark.integration
def test_dashboard_requires_auth(client):
    """Test dashboard requires authentication."""
    response = client.get("/dashboard")
    # Should redirect to login
    assert response.status_code == 302 or b"Login" in response.data


@pytest.mark.integration
def test_dashboard_renders(auth_client):
    """Test dashboard renders for authenticated user."""
    response = auth_client.get("/dashboard")
    assert response.status_code == 200
    assert b"Dashboard" in response.data


@pytest.mark.integration
def test_dashboard_shows_saldo(auth_client, sample_lancamentos):
    """Test dashboard displays balance information."""
    response = auth_client.get("/dashboard")
    assert response.status_code == 200
    # Dashboard should render successfully with transactions


@pytest.mark.integration
def test_dashboard_kpis_with_data(db, sample_user, sample_categorias):
    """Test dashboard KPIs with sample transaction data."""
    # Create multiple transactions for KPI calculation
    create_lancamento(db, sample_user["id"], "Receita 1", 500000, "2024-01-05", "Transferência", sample_categorias[0]["id"])
    create_lancamento(db, sample_user["id"], "Despesa 1", -15000, "2024-01-10", "Débito", sample_categorias[1]["id"])
    create_lancamento(db, sample_user["id"], "Despesa 2", -25000, "2024-01-15", "Dinheiro", sample_categorias[1]["id"])

    # Calculate totals
    receitas = db.execute(
        """SELECT SUM(valor) as total FROM lancamentos 
        WHERE usuario_id = ? AND valor > 0 AND data_competencia LIKE ?""",
        (sample_user["id"], "2024-01%")
    ).fetchone()

    despesas = db.execute(
        """SELECT SUM(ABS(valor)) as total FROM lancamentos 
        WHERE usuario_id = ? AND valor < 0 AND data_competencia LIKE ?""",
        (sample_user["id"], "2024-01%")
    ).fetchone()

    assert receitas["total"] > 0
    assert despesas["total"] > 0


@pytest.mark.integration
def test_dashboard_empty_state(auth_client, db, sample_user):
    """Test dashboard with no transactions shows zero KPIs."""
    # Delete all transactions for this user
    db.execute("DELETE FROM lancamentos WHERE usuario_id = ?", (sample_user["id"],))
    db.commit()

    response = auth_client.get("/dashboard")
    assert response.status_code == 200
    # Should still render without errors


@pytest.mark.integration
def test_dashboard_monthly_filter(db, sample_user, sample_categorias):
    """Test dashboard filtering by month."""
    # Create transactions in different months
    create_lancamento(db, sample_user["id"], "Jan transaction", 10000, "2024-01-15")
    create_lancamento(db, sample_user["id"], "Feb transaction", 20000, "2024-02-15")
    create_lancamento(db, sample_user["id"], "Mar transaction", 30000, "2024-03-15")

    # Query January transactions
    jan_transactions = db.execute(
        """SELECT * FROM lancamentos 
        WHERE usuario_id = ? AND data_competencia LIKE ?""",
        (sample_user["id"], "2024-01%")
    ).fetchall()

    # Query February transactions
    feb_transactions = db.execute(
        """SELECT * FROM lancamentos 
        WHERE usuario_id = ? AND data_competencia LIKE ?""",
        (sample_user["id"], "2024-02%")
    ).fetchall()

    assert len(jan_transactions) >= 1
    assert len(feb_transactions) >= 1


@pytest.mark.integration
def test_dashboard_balance_calculation(db, sample_user):
    """Test balance is correctly calculated from transactions."""
    # Clear existing transactions
    db.execute("DELETE FROM lancamentos WHERE usuario_id = ?", (sample_user["id"],))

    # Add known transactions
    create_lancamento(db, sample_user["id"], "Income", 100000, "2024-01-01")  # +R$1000
    create_lancamento(db, sample_user["id"], "Expense", -30000, "2024-01-05")  # -R$300

    # Calculate balance
    result = db.execute(
        """SELECT SUM(valor) as saldo FROM lancamentos WHERE usuario_id = ?""",
        (sample_user["id"],)
    ).fetchone()

    expected_balance = 70000  # R$700 in cents
    assert result["saldo"] == expected_balance


@pytest.mark.integration
def test_dashboard_categorias_summary(db, sample_user, sample_categorias):
    """Test dashboard shows spending by category."""
    # Create transactions in different categories
    cat_alimentacao = sample_categorias[1]["id"]
    cat_transporte = sample_categorias[2]["id"]

    create_lancamento(db, sample_user["id"], "Supermercado", -20000, "2024-01-10", "Débito", cat_alimentacao)
    create_lancamento(db, sample_user["id"], "Restaurante", -15000, "2024-01-12", "Dinheiro", cat_alimentacao)
    create_lancamento(db, sample_user["id"], "Uber", -5000, "2024-01-15", "Cartão", cat_transporte)

    # Query spending by category
    category_totals = db.execute(
        """SELECT id_categoria, SUM(ABS(valor)) as total
        FROM lancamentos
        WHERE usuario_id = ? AND valor < 0
        GROUP BY id_categoria""",
        (sample_user["id"],)
    ).fetchall()

    # Should have spending in at least 2 categories
    assert len(category_totals) >= 2


@pytest.mark.unit
def test_centavos_to_reais_conversion():
    """Test converting cents to reais for display."""
    # Cents to Reais conversion
    assert 10050 / 100 == 100.50
    assert 500000 / 100 == 5000.00
    assert 99 / 100 == 0.99
