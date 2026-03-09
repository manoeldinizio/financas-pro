import sqlite3
import random
import logging
import traceback
from datetime import date, timedelta
import os
import sys

# Tenta importar o gerador de hash seguro (padrão do Flask-Login)
try:
    from werkzeug.security import generate_password_hash
except ImportError:
    print("ERRO: O pacote 'werkzeug' não foi encontrado. Certifique-se de estar no ambiente virtual correto.")
    sys.exit(1)

# Configuração do Logger Robusto
LOG_FILE = "e2e_homologacao.log"
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | [%(levelname)s] | %(message)s',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("E2E_Tester")

# Sufixo de e-mail exclusivo para garantir que não apagamos contas reais
DOMAIN_TEST = "@homologacao.financaspro"

def get_db():
    """Tenta conectar ao banco de dados de forma resiliente."""
    db_paths = ["database.db", "instance/financas.db", "financas.db", "db.sqlite3"]
    for path in db_paths:
        if os.path.exists(path):
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn, path
    
    logger.error("Falha: Ficheiro de base de dados SQLite não encontrado.")
    raise FileNotFoundError("Base de dados não encontrada.")

def limpar_dados_teste():
    """Remove agressivamente todos os dados das contas de homologação."""
    logger.info("Iniciando varredura e limpeza de dados de teste...")
    conn, path = get_db()
    cursor = conn.cursor()
    
    try:
        usuarios = cursor.execute(
            "SELECT id FROM usuarios WHERE email LIKE ?", (f"%{DOMAIN_TEST}",)
        ).fetchall()
        
        if not usuarios:
            logger.info("Nenhum dado de teste encontrado para limpar.")
            return

        for u in usuarios:
            uid = u["id"]
            tabelas = ["lancamentos", "contas", "cartoes", "categorias", "orcamentos", "metas", "telegram_usuarios", "telegram_codigos"]
            for tab in tabelas:
                try:
                    cursor.execute(f"DELETE FROM {tab} WHERE usuario_id=?", (uid,))
                except sqlite3.OperationalError:
                    pass # Ignora se a tabela não existir
            
            cursor.execute("DELETE FROM usuarios WHERE id=?", (uid,))
            logger.info(f"Limpeza concluída para o utilizador ID {uid}.")
            
        conn.commit()
        logger.info("✅ Todos os dados de homologação foram expurgados com sucesso!")
    except Exception as e:
        logger.error(f"Erro ao limpar dados: {e}")
        logger.error(traceback.format_exc())
    finally:
        conn.close()


def injetar_dados_teste():
    """Cria o ecossistema financeiro para os testes End-to-End."""
    logger.info("Iniciando Injeção de Dados de Homologação (Seed)...")
    conn, path = get_db()
    cursor = conn.cursor()
    
    try:
        # 1. Limpa testes anteriores para não duplicar
        limpar_dados_teste()
        
        senha_hash = generate_password_hash("Teste@123")
        hoje = date.today()
        
        # 2. Criar Admin de Teste
        cursor.execute(
            "INSERT INTO usuarios (nome, email, senha, is_admin) VALUES (?, ?, ?, 1)",
            ("Admin Homologação", f"admin{DOMAIN_TEST}", senha_hash)
        )
        admin_id = cursor.lastrowid
        
        # 3. Criar Usuário Comum de Teste
        cursor.execute(
            "INSERT INTO usuarios (nome, email, senha, is_admin) VALUES (?, ?, ?, 0)",
            ("Usuário Homologação", f"user{DOMAIN_TEST}", senha_hash)
        )
        user_id = cursor.lastrowid
        
        logger.info(f"Contas criadas: Admin (ID: {admin_id}) e User (ID: {user_id})")

        # 4. Loop para criar infraestrutura para as duas contas
        for uid in [admin_id, user_id]:
            # Categorias
            cats = [("Alimentação", "Despesa"), ("Transporte", "Despesa"), ("Salário", "Receita"), ("Assinaturas", "Despesa")]
            cat_ids = []
            for nome, tipo in cats:
                cursor.execute("INSERT INTO categorias (usuario_id, nome, tipo, ativo) VALUES (?, ?, ?, 1)", (uid, nome, tipo))
                cat_ids.append((cursor.lastrowid, tipo))
            
            # Contas Bancárias
            cursor.execute("INSERT INTO contas (usuario_id, nome, saldo_atual) VALUES (?, ?, ?)", (uid, "Banco Teste Nubank", 500000)) # R$ 5.000
            conta_id = cursor.lastrowid
            
            # Cartões de Crédito
            cursor.execute("INSERT INTO cartoes (usuario_id, nome, limite, fechamento, vencimento) VALUES (?, ?, ?, 1, 10)", (uid, "Cartão Black Teste", 1000000)) # R$ 10.000
            cartao_id = cursor.lastrowid
            
            # Orçamento e Meta
            cursor.execute("INSERT INTO orcamentos (usuario_id, id_categoria, valor, ano_mes) VALUES (?, ?, ?, ?)", (uid, cat_ids[0][0], 150000, hoje.strftime("%Y-%m"))) # R$ 1500 Alim.
            cursor.execute("INSERT INTO metas (usuario_id, nome, valor_alvo, valor_atual, data_prazo, ativa) VALUES (?, ?, ?, ?, ?, 1)", (uid, "Viagem E2E", 500000, 100000, (hoje + timedelta(days=90)).strftime("%Y-%m-%d")))
            
            # Lançamentos Massivos (Massa de Teste Realista)
            logger.info(f"A gerar 30 transações para o utilizador ID {uid}...")
            for i in range(30):
                dias_offset = random.randint(-30, 10)
                data_lanc = (hoje + timedelta(days=dias_offset)).strftime("%Y-%m-%d")
                cat_id, tipo = random.choice(cat_ids)
                
                is_receita = tipo == "Receita"
                valor_cent = random.randint(1000, 15000) if not is_receita else random.randint(300000, 600000)
                valor_db = valor_cent if is_receita else -valor_cent
                
                realizado = "SIM" if dias_offset <= 0 else "NAO"
                meio = f"conta_{conta_id}" if random.choice([True, False]) else f"cartao_{cartao_id}"
                
                cursor.execute("""
                    INSERT INTO lancamentos (usuario_id, valor, descricao, data_competencia, data_pagamento, id_categoria, meio_pagamento, realizado, vencimento)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (uid, valor_db, f"Transação Teste {i}", data_lanc, data_lanc if realizado == "SIM" else None, cat_id, meio, realizado, data_lanc))

        conn.commit()
        logger.info("✅ Dados de homologação injetados com sucesso!")
        logger.info("=" * 50)
        logger.info("🔑 CREDENCIAIS PARA TESTE:")
        logger.info(f"   Admin: admin{DOMAIN_TEST} | Senha: Teste@123")
        logger.info(f"   Usuário: user{DOMAIN_TEST}  | Senha: Teste@123")
        logger.info("=" * 50)

    except Exception as e:
        logger.error(f"Falha crítica na injeção de dados: {e}")
        logger.error(traceback.format_exc())
    finally:
        conn.close()

if __name__ == "__main__":
    print("\n--- FERRAMENTA DE HOMOLOGAÇÃO E2E: FINANÇASPRO ---")
    print("1. [INJETAR] Gerar Ambiente de Teste (Cria contas e transações)")
    print("2. [LIMPAR] Excluir Ambiente de Teste (Apaga tudo com sufixo @homologacao)")
    print("3. Sair")
    
    opcao = input("\nSelecione uma opção (1/2/3): ").strip()
    if opcao == "1":
        injetar_dados_teste()
    elif opcao == "2":
        limpar_dados_teste()
    else:
        print("Operação cancelada.")