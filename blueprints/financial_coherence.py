from __future__ import annotations

import logging
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Sequence

from services import _centavos_to_reais
from financial_queries import resumo_fluxo_mes, serie_fluxo_ano
from implantacao_snapshots import (
    competencia_snapshot_cartao,
    fetch_snapshot_rows,
    mes_base_implantacao,
    patrimonio_implantado_resumo,
    table_cols,
    total_faturas_implantadas_mes,
)
from patrimonio_snapshots import patrimonio_snapshot_por_mes
from common import _lancamentos_sql_ctx

_log = logging.getLogger(__name__)




def auditar_cartoes_implantados(conn: sqlite3.Connection, uid: int, mes_padrao: str, *, contexto: str = 'coerencia:cartoes') -> List[Dict[str, Any]]:
    itens: List[Dict[str, Any]] = []
    try:
        rows = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_cartoes_snapshot',
            order_candidates=[('cartao_nome', 'cartao_nome COLLATE NOCASE'), ('cartao_id', 'cartao_id')],
            contexto=contexto,
        )
        if not rows:
            return itens
        _, lanc_expr = _lancamentos_sql_ctx(conn, f'{contexto}:lancamentos')
        cartoes_cols = table_cols(conn, 'cartoes', contexto=contexto)
        dia_fech_col = 'dia_fechamento' in cartoes_cols
        dia_venc_col = 'dia_vencimento' in cartoes_cols
        cartoes_atual = {
            int(row['id'] or 0): dict(row)
            for row in conn.execute(
                f"SELECT id, nome, {'dia_fechamento' if dia_fech_col else '1 AS dia_fechamento'}, {'dia_vencimento' if dia_venc_col else '10 AS dia_vencimento'} FROM cartoes WHERE usuario_id = ?",
                (uid,),
            ).fetchall()
        }
        mes_base = mes_base_implantacao(conn, uid, contexto=contexto)
        for row in rows:
            cartao_id = int(row.get('cartao_id') or 0)
            atual = cartoes_atual.get(cartao_id) or {}
            nome = str(row.get('cartao_nome') or atual.get('nome') or f'Cartão #{cartao_id}')
            dia_fechamento = atual.get('dia_fechamento')
            dia_vencimento = atual.get('dia_vencimento')
            mes_impl = competencia_snapshot_cartao(
                row,
                data_base=(mes_base + '-01') if mes_base else None,
                dia_fechamento=dia_fechamento,
                dia_vencimento=dia_vencimento,
                contexto=f'{contexto}:competencia',
            )
            meio = f'cartao_{cartao_id}'
            raw_pendente = 0
            total_pago_cent = 0
            if atual and mes_impl:
                raw_pendente = int((conn.execute(
                    f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO' AND {lanc_expr['ciclo_ref']} = ?",
                    (uid, meio, mes_impl),
                ).fetchone() or {'total': 0})['total'] or 0)
                total_pago_cent = int((conn.execute(
                    "SELECT COALESCE(SUM(valor),0) AS total FROM pagamentos_fatura WHERE usuario_id = ? AND cartao_id = ? AND ano_mes = ?",
                    (uid, cartao_id, mes_impl),
                ).fetchone() or {'total': 0})['total'] or 0)
            fatura_impl_cent = max(0, int(row.get('fatura_aberta') or 0))
            fatura_aberta_agora_cent = max(0, -raw_pendente) + fatura_impl_cent
            if not atual:
                status = 'Cartão removido'
                ok = False
            elif fatura_impl_cent <= 0:
                status = 'Sem saldo implantado'
                ok = True
            elif total_pago_cent >= fatura_impl_cent:
                status = 'Liquidada'
                ok = True
            else:
                status = 'Em aberto'
                ok = False
            itens.append({
                'cartao': nome,
                'ano_mes': mes_impl or str(mes_padrao or '')[:7],
                'limite_utilizado': _centavos_to_reais(int(row.get('limite_utilizado') or 0), 0.0),
                'fatura_implantada': _centavos_to_reais(fatura_impl_cent, 0.0),
                'fatura_aberta_agora': _centavos_to_reais(fatura_aberta_agora_cent, 0.0),
                'status': status,
                'ok': ok,
            })
    except Exception as e:
        _log.warning('[auditoria] cartoes implantação uid=%s: %s', uid, e)
    return itens


def auditar_recorrencias_implantadas(conn: sqlite3.Connection, uid: int, mes_padrao: str, *, contexto: str = 'coerencia:recorrencias') -> List[Dict[str, Any]]:
    itens: List[Dict[str, Any]] = []
    try:
        rows = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_recorrentes_snapshot',
            order_candidates=[('descricao', 'descricao COLLATE NOCASE'), ('recorrente_id', 'recorrente_id')],
            contexto=contexto,
        )
        if not rows:
            return itens
        mes_base_default = mes_base_implantacao(conn, uid, contexto=contexto) or str(mes_padrao or '')[:7]
        _, lanc_expr = _lancamentos_sql_ctx(conn, f'{contexto}:lancamentos', alias='l')
        for row in rows:
            recorrente_id = int(row.get('recorrente_id') or 0)
            if recorrente_id <= 0:
                continue
            descricao = str(row.get('descricao') or f'Recorrência #{recorrente_id}')
            meio_label = str(row.get('meio_label') or row.get('meio_pagamento') or 'Dinheiro')
            mes_base = str(row.get('data_base') or mes_base_default or '')[:7]
            exec_rows = conn.execute(
                f"SELECT COALESCE({lanc_expr['realizado']},'SIM') AS realizado FROM recorrentes_execucoes e JOIN lancamentos l ON l.id = e.lancamento_id WHERE e.usuario_id = ? AND e.recorrente_id = ? AND (e.ano_mes = ? OR e.ano_mes LIKE ?) ORDER BY l.id DESC",
                (uid, recorrente_id, mes_base, f'{mes_base}%'),
            ).fetchall()
            has_gen = bool(exec_rows)
            has_paid = any(str(r['realizado'] or 'SIM').upper() == 'SIM' for r in exec_rows)
            has_pending = any(str(r['realizado'] or 'SIM').upper() != 'SIM' for r in exec_rows)
            esperado = str(row.get('status_mes') or 'pendente').strip().lower()
            if esperado == 'pago':
                reflexo = 'Gerada e paga no mês-base' if has_paid else ('Gerada e pendente no mês-base' if has_gen else 'Sem lançamento gerado no mês-base')
                ok = has_paid
            elif esperado == 'pausado':
                reflexo = 'Sem lançamento gerado no mês-base' if not has_gen else ('Gerada e paga no mês-base' if has_paid else 'Gerada e pendente no mês-base')
                ok = not has_gen
            else:
                reflexo = 'Gerada e pendente no mês-base' if has_pending else ('Gerada e paga no mês-base' if has_paid else 'Sem lançamento gerado no mês-base')
                ok = has_pending
            itens.append({
                'recorrente_id': recorrente_id,
                'descricao': descricao,
                'meio_label': meio_label,
                'valor': _centavos_to_reais(int(row.get('valor') or 0), 0.0),
                'mes_base': mes_base,
                'esperado': 'Pago' if esperado == 'pago' else ('Pausado' if esperado == 'pausado' else 'Pendente'),
                'reflexo': reflexo,
                'ok': ok,
            })
    except Exception as e:
        _log.warning('[auditoria] recorrencias implantação uid=%s: %s', uid, e)
    return itens


def auditar_contratos_implantados(
    conn: sqlite3.Connection,
    uid: int,
    mes_padrao: str,
    *,
    contexto: str = 'coerencia:contratos',
    enrich_financiamento: Optional[Callable[[dict], dict]] = None,
) -> List[Dict[str, Any]]:
    itens: List[Dict[str, Any]] = []
    try:
        mes_base_default = mes_base_implantacao(conn, uid, contexto=contexto) or str(mes_padrao or '')[:7]
        fin_rows = fetch_snapshot_rows(
            conn, uid, 'implantacao_financiamentos_snapshot',
            order_candidates=[('nome', 'nome COLLATE NOCASE'), ('financiamento_id', 'financiamento_id')],
            contexto=f'{contexto}:financiamentos',
        )
        con_rows = fetch_snapshot_rows(
            conn, uid, 'implantacao_consorcios_snapshot',
            order_candidates=[('nome', 'nome COLLATE NOCASE'), ('consorcio_id', 'consorcio_id')],
            contexto=f'{contexto}:consorcios',
        )
        div_rows = fetch_snapshot_rows(
            conn, uid, 'implantacao_dividas_snapshot',
            order_candidates=[('descricao', 'descricao COLLATE NOCASE'), ('patrimonio_id', 'patrimonio_id')],
            contexto=f'{contexto}:dividas',
        )
        if enrich_financiamento is None:
            try:
                from financiamento import _enrich as enrich_financiamento  # import direto — evita dependencia circular via config
            except Exception:
                enrich_financiamento = None
        fin_oper = {int(row['id'] or 0): dict(row) for row in conn.execute(
            "SELECT id, nome, COALESCE(status,'EM_ANDAMENTO') AS status, ativo FROM financiamentos WHERE usuario_id = ?",
            (uid,),
        ).fetchall()}
        con_oper = {int(row['id'] or 0): dict(row) for row in conn.execute(
            "SELECT id, nome, COALESCE(status,'EM_ANDAMENTO') AS status, ativo FROM consorcios WHERE usuario_id = ?",
            (uid,),
        ).fetchall()}
        patr_cols = table_cols(conn, 'patrimonio', contexto=contexto)
        ativo_expr = 'COALESCE(ativo,1) AS ativo' if 'ativo' in patr_cols else '1 AS ativo'
        div_oper = {int(row['id'] or 0): dict(row) for row in conn.execute(
            f"SELECT id, descricao, {ativo_expr} FROM patrimonio WHERE usuario_id = ? AND lower(tipo)='divida'",
            (uid,),
        ).fetchall()}

        def _status_obrig(tipo_tag: str, item_id: int, mes_base: str) -> str:
            tag = f'implantacao-{tipo_tag}:{item_id}:{mes_base}'
            row = conn.execute(
                "SELECT COALESCE(realizado,'NAO') AS realizado FROM lancamentos WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ? ORDER BY id DESC LIMIT 1",
                (uid, f'%{tag}%', mes_base),
            ).fetchone()
            if not row:
                return 'sem_obrigacao'
            return 'paga' if str(row['realizado'] or 'NAO').upper() == 'SIM' else 'pendente'

        def _avaliar_item(*, tipo_label: str, tipo_key: str, contrato_id: int, nome: str, mes_base: str, existe: bool, status_atual: str, ativo: bool) -> None:
            obrig_status = _status_obrig(tipo_key, contrato_id, mes_base)
            if not existe:
                reflexo = 'Contrato não encontrado no módulo operacional'
                ok = False
            elif status_atual in {'PAUSADO', 'QUITADO'} or not ativo:
                if obrig_status == 'pendente':
                    reflexo = 'Contrato pausado/quitado, mas ainda com obrigação pendente no mês'
                    ok = False
                elif obrig_status == 'paga':
                    reflexo = 'Contrato pausado/quitado já conciliado no mês'
                    ok = True
                else:
                    reflexo = 'Contrato pausado/quitado sem obrigação do mês'
                    ok = True
            else:
                if obrig_status == 'sem_obrigacao':
                    reflexo = 'Contrato ativo sem obrigação do mês refletida'
                    ok = False
                elif obrig_status == 'paga':
                    reflexo = 'Contrato ativo com obrigação do mês já baixada'
                    ok = True
                else:
                    reflexo = 'Contrato ativo com obrigação do mês pendente'
                    ok = True
            itens.append({
                'tipo': tipo_label,
                'tipo_key': tipo_key,
                'contrato_id': contrato_id,
                'nome': nome,
                'mes_base': mes_base,
                'status': status_atual,
                'reflexo': reflexo,
                'ok': ok,
            })

        for row in fin_rows:
            financiamento_id = int(row.get('financiamento_id') or 0)
            mes_base = str(row.get('data_base') or mes_base_default or '')[:7]
            atual = dict(fin_oper.get(financiamento_id) or {})
            if atual and enrich_financiamento is not None:
                try:
                    atual = enrich_financiamento(atual)
                except Exception:
                    pass
            existe = bool(atual)
            status_atual = str((atual.get('status') if atual else row.get('status')) or 'EM_ANDAMENTO').upper()
            ativo = bool(atual and int(atual.get('ativo') or 0) == 1)
            nome = str(row.get('nome') or atual.get('nome') or f'Financiamento #{financiamento_id}')
            _avaliar_item(tipo_label='Financiamento', tipo_key='financiamento', contrato_id=financiamento_id, nome=nome, mes_base=mes_base, existe=existe, status_atual=status_atual, ativo=ativo)

        for row in con_rows:
            consorcio_id = int(row.get('consorcio_id') or 0)
            mes_base = str(row.get('data_base') or mes_base_default or '')[:7]
            atual = dict(con_oper.get(consorcio_id) or {})
            existe = bool(atual)
            status_atual = str((atual.get('status') if atual else row.get('status')) or 'EM_ANDAMENTO').upper()
            ativo = bool(atual and int(atual.get('ativo') or 0) == 1)
            nome = str(row.get('nome') or atual.get('nome') or f'Consórcio #{consorcio_id}')
            _avaliar_item(tipo_label='Consórcio', tipo_key='consorcio', contrato_id=consorcio_id, nome=nome, mes_base=mes_base, existe=existe, status_atual=status_atual, ativo=ativo)

        for row in div_rows:
            patrimonio_id = int(row.get('patrimonio_id') or 0)
            mes_base = str(row.get('data_base') or mes_base_default or '')[:7]
            atual = dict(div_oper.get(patrimonio_id) or {})
            existe = bool(atual)
            status_atual = str((row.get('status') if row else 'EM_ANDAMENTO') or 'EM_ANDAMENTO').upper()
            ativo = bool(not atual or int(atual.get('ativo') or 0) == 1)
            nome = str(row.get('descricao') or atual.get('descricao') or f'Dívida #{patrimonio_id}')
            _avaliar_item(tipo_label='Dívida', tipo_key='divida', contrato_id=patrimonio_id, nome=nome, mes_base=mes_base, existe=existe, status_atual=status_atual, ativo=ativo)
    except Exception as e:
        _log.warning('[auditoria] contratos implantação uid=%s: %s', uid, e)
    return itens


def montar_auditoria_implantacao(
    conn: sqlite3.Connection,
    uid: int,
    mes_padrao: str,
    *,
    enrich_financiamento: Optional[Callable[[dict], dict]] = None,
) -> Dict[str, Any]:
    resumo_base = {
        'mes_base': mes_base_implantacao(conn, uid, contexto='coerencia:mes_base'),
        'recorrencias_alertas': 0,
        'contratos_alertas': 0,
        'orcamento_alertas': 0,
        'patrimonio_alertas': 0,
        'faturas_alertas': 0,
        'relatorios_alertas': 0,
        'coerencia_alertas_total': 0,
    }
    cartoes = auditar_cartoes_implantados(conn, uid, mes_padrao, contexto='coerencia:cartoes')
    recorrencias = auditar_recorrencias_implantadas(conn, uid, mes_padrao, contexto='coerencia:recorrencias')
    contratos = auditar_contratos_implantados(conn, uid, mes_padrao, contexto='coerencia:contratos', enrich_financiamento=enrich_financiamento)
    coerencia = avaliar_coerencia_implantacao(
        conn, uid, mes_padrao,
        implantacao_cartoes=cartoes,
        implantacao_recorrencias_aud=recorrencias,
        implantacao_contratos_aud=contratos,
        enrich_financiamento=enrich_financiamento,
    )
    resumo = dict(resumo_base)
    resumo.update(coerencia.get('resumo') or {})
    return {
        'implantacao_cartoes': cartoes,
        'implantacao_recorrencias_aud': recorrencias,
        'implantacao_contratos_aud': contratos,
        'implantacao_coerencia_extra': list(coerencia.get('itens') or []),
        'implantacao_resumo': resumo,
    }

def valor_mensal_recorrente_cents(valor_cents: int, frequencia: str | None) -> int:
    freq = str(frequencia or 'mensal').strip().lower()
    base = int(valor_cents or 0)
    if freq == 'semanal':
        return int(round(base * 52 / 12.0))
    if freq == 'anual':
        return int(round(base / 12.0))
    return base


def resumo_relatorio_anual_mes(conn: sqlite3.Connection, uid: int, mes_ref: str, *, contexto: str) -> Dict[str, int]:
    ano = int(str(mes_ref or '')[:4] or 0)
    serie = serie_fluxo_ano(conn, uid, ano, contexto=contexto)
    alvo = next((item for item in serie if item.get('mes') == mes_ref), None) or {}
    return {
        'entradas_cent': int(alvo.get('entradas_cent', 0) or 0),
        'saidas_cent': int(alvo.get('saidas_cent', 0) or 0),
    }


def total_orcamento_mes(conn: sqlite3.Connection, uid: int, mes_ref: str) -> tuple[int, int]:
    row = conn.execute(
        'SELECT COUNT(*) AS c, COALESCE(SUM(COALESCE(valor,0)),0) AS total FROM orcamentos WHERE usuario_id=? AND ano_mes=?',
        (uid, mes_ref),
    ).fetchone()
    return int((row or {'c': 0})['c'] or 0), int((row or {'total': 0})['total'] or 0)


def piso_obrigacoes_mes(
    conn: sqlite3.Connection,
    uid: int,
    mes_ref: str,
    *,
    contexto: str,
    enrich_financiamento: Optional[Callable[[dict], dict]] = None,
) -> Dict[str, int]:
    recorrentes_cent = 0
    contratos_cent = 0
    faturas_impl_cent = 0

    try:
        rec_rows = conn.execute(
            'SELECT valor, frequencia FROM recorrentes WHERE usuario_id=? AND COALESCE(ativo,1)=1',
            (uid,),
        ).fetchall()
        for r in rec_rows:
            valor_cent = int(r['valor'] or 0)
            if valor_cent < 0:
                recorrentes_cent += abs(valor_mensal_recorrente_cents(valor_cent, r['frequencia'] if 'frequencia' in r.keys() else 'mensal'))
    except Exception as e:
        _log.warning('[coerencia] piso recorrentes uid=%s mes=%s: %s', uid, mes_ref, e)

    try:
        fin_rows = conn.execute(
            'SELECT * FROM financiamentos WHERE usuario_id=? AND COALESCE(ativo,1)=1',
            (uid,),
        ).fetchall()
        if enrich_financiamento is None:
            try:
                from financiamento import _enrich as enrich_financiamento  # import direto — evita dependencia circular via config
            except Exception:
                enrich_financiamento = None
        for row in fin_rows:
            data = dict(row)
            if enrich_financiamento is not None:
                try:
                    data = enrich_financiamento(data)
                except Exception:
                    pass
            status = str(data.get('status') or 'EM_ANDAMENTO').upper()
            if status in {'QUITADO', 'PAUSADO'}:
                continue
            prestacao_atual = float(data.get('prestacao_atual') or 0.0)
            contratos_cent += max(0, int(round(prestacao_atual * 100)))
    except Exception as e:
        _log.warning('[coerencia] piso financiamentos uid=%s mes=%s: %s', uid, mes_ref, e)

    try:
        con_rows = conn.execute(
            'SELECT parcela_valor, status FROM consorcios WHERE usuario_id=? AND COALESCE(ativo,1)=1',
            (uid,),
        ).fetchall()
        for row in con_rows:
            status = str((row['status'] if 'status' in row.keys() else 'EM_ANDAMENTO') or 'EM_ANDAMENTO').upper()
            if status in {'QUITADO', 'PAUSADO'}:
                continue
            contratos_cent += abs(int(row['parcela_valor'] or 0))
    except Exception as e:
        _log.warning('[coerencia] piso consorcios uid=%s mes=%s: %s', uid, mes_ref, e)

    try:
        faturas_impl_cent = total_faturas_implantadas_mes(conn, uid, mes_ref, contexto=f'{contexto}:faturas')
    except Exception as e:
        _log.warning('[coerencia] piso faturas uid=%s mes=%s: %s', uid, mes_ref, e)

    total_cent = recorrentes_cent + contratos_cent + faturas_impl_cent
    return {
        'recorrentes_cent': recorrentes_cent,
        'contratos_cent': contratos_cent,
        'faturas_impl_cent': faturas_impl_cent,
        'total_cent': total_cent,
    }


def avaliar_coerencia_implantacao(
    conn: sqlite3.Connection,
    uid: int,
    mes_padrao: str,
    *,
    implantacao_cartoes: Sequence[dict],
    implantacao_recorrencias_aud: Sequence[dict],
    implantacao_contratos_aud: Sequence[dict],
    enrich_financiamento: Optional[Callable[[dict], dict]] = None,
) -> Dict[str, Any]:
    mes_base = str(mes_base_implantacao(conn, uid, contexto='coerencia:mes_base') or mes_padrao or '')[:7] or None
    resumo = {
        'mes_base': mes_base,
        'recorrencias_alertas': sum(1 for r in implantacao_recorrencias_aud if not r.get('ok')),
        'contratos_alertas': sum(1 for r in implantacao_contratos_aud if not r.get('ok')),
        'orcamento_alertas': 0,
        'patrimonio_alertas': 0,
        'faturas_alertas': 0,
        'relatorios_alertas': 0,
        'coerencia_alertas_total': 0,
    }
    itens: List[Dict[str, Any]] = []
    mes_ref = str(mes_base or mes_padrao or '')[:7]
    if not mes_ref:
        return {'mes_base': mes_base, 'itens': itens, 'resumo': resumo}

    try:
        qtd_orc, total_orc = total_orcamento_mes(conn, uid, mes_ref)
        piso = piso_obrigacoes_mes(conn, uid, mes_ref, contexto='coerencia:piso', enrich_financiamento=enrich_financiamento)
        if implantacao_recorrencias_aud or implantacao_contratos_aud or piso['total_cent'] > 0:
            ok_orc = qtd_orc > 0 and total_orc > 0
            ok_piso = piso['total_cent'] <= 0 or total_orc >= piso['total_cent']
            itens.append({
                'area': 'Planejamento',
                'reflexo': 'Orçamento do mês-base existe e cobre o piso financeiro recorrente.' if (ok_orc and ok_piso) else ('Orçamento existe, mas ficou abaixo do piso financeiro esperado.' if ok_orc else 'Mês-base com compromissos recorrentes, mas sem orçamento útil cadastrado.'),
                'detalhe': f"{mes_ref} · peças={qtd_orc} · orçado={_centavos_to_reais(total_orc, 0.0):.2f} · piso={_centavos_to_reais(piso['total_cent'], 0.0):.2f} (rec={_centavos_to_reais(piso['recorrentes_cent'], 0.0):.2f}, contratos={_centavos_to_reais(piso['contratos_cent'], 0.0):.2f}, faturas={_centavos_to_reais(piso['faturas_impl_cent'], 0.0):.2f})",
                'ok': bool(ok_orc and ok_piso),
                'status': 'OK' if (ok_orc and ok_piso) else 'REVISAR',
                'impacto': 'Orçamento desalinhado com a realidade' if not (ok_orc and ok_piso) else '—',
                'acao_label': 'Ver planejamento' if not (ok_orc and ok_piso) else '—',
                'acao_url': '/orcamento',
                'acao_tipo': 'link',
            })
            resumo['orcamento_alertas'] = 0 if (ok_orc and ok_piso) else 1

        fluxo_mes = resumo_fluxo_mes(conn, uid, mes_ref, contexto='coerencia:resumo_mes')
        fluxo_anual_mes = resumo_relatorio_anual_mes(conn, uid, mes_ref, contexto='coerencia:resumo_anual')
        ok_rel = (fluxo_mes['entradas_cent'] == fluxo_anual_mes['entradas_cent'] and fluxo_mes['saidas_cent'] == fluxo_anual_mes['saidas_cent'])
        itens.append({
            'area': 'Relatórios',
            'reflexo': 'Relatório mensal e anual enxergam o mesmo fluxo no mês-base.' if ok_rel else 'Relatório mensal e anual divergiram no fechamento do mês-base.',
            'detalhe': f"{mes_ref} · mensal=({_centavos_to_reais(fluxo_mes['entradas_cent'], 0.0):.2f}/{_centavos_to_reais(fluxo_mes['saidas_cent'], 0.0):.2f}) · anual=({_centavos_to_reais(fluxo_anual_mes['entradas_cent'], 0.0):.2f}/{_centavos_to_reais(fluxo_anual_mes['saidas_cent'], 0.0):.2f}) · lançamentos={fluxo_mes['qtd']}",
            'ok': ok_rel,
            'status': 'OK' if ok_rel else 'REVISAR',
            'impacto': 'Pode distorcer gráficos anuais' if not ok_rel else '—',
            'acao_label': 'Ver relatório' if not ok_rel else '—',
            'acao_url': '/relatorio',
            'acao_tipo': 'link',
        })
        resumo['relatorios_alertas'] = 0 if ok_rel else 1

        cartoes_mes_base = [c for c in implantacao_cartoes if str(c.get('ano_mes') or '')[:7] == mes_ref]
        if cartoes_mes_base:
            ok_fat = all(bool(c.get('ok')) for c in cartoes_mes_base)
            total_impl = round(sum(float(c.get('fatura_implantada') or 0.0) for c in cartoes_mes_base), 2)
            total_aberto = round(sum(float(c.get('fatura_aberta_agora') or 0.0) for c in cartoes_mes_base), 2)
            itens.append({
                'area': 'Faturas',
                'reflexo': 'Todas as faturas implantadas do mês-base seguem coerentes no operacional.' if ok_fat else 'Há cartão implantado cujo saldo/fatura do mês-base perdeu coerência no operacional.',
                'detalhe': f'{mes_ref} · cartões={len(cartoes_mes_base)} · implantado={total_impl:.2f} · aberto_agora={total_aberto:.2f}',
                'ok': ok_fat,
                'status': 'OK' if ok_fat else 'REVISAR',
                'impacto': 'Pendências do mês-base podem não bater com o operacional atual.' if not ok_fat else '—',
                'acao_label': 'Ver faturas' if not ok_fat else '—',
                'acao_url': '/faturas',
                'acao_tipo': 'link',
            })
            resumo['faturas_alertas'] = 0 if ok_fat else 1

        qtd_impl_patr = int((conn.execute('SELECT COUNT(*) AS c FROM implantacao_patrimonio_snapshot WHERE usuario_id=?', (uid,)).fetchone() or {'c': 0})['c'] or 0)
        qtd_impl_div = int((conn.execute('SELECT COUNT(*) AS c FROM implantacao_dividas_snapshot WHERE usuario_id=?', (uid,)).fetchone() or {'c': 0})['c'] or 0)
        if (qtd_impl_patr + qtd_impl_div) > 0:
            patr_row = patrimonio_snapshot_por_mes(conn, uid, mes_ref, contexto='coerencia:patrimonio_snapshot')
            esperado = patrimonio_implantado_resumo(conn, uid, contexto='coerencia:patrimonio')
            ok_patr = patr_row is not None
            valor_patr_cent = int((patr_row.get('patrimonio_liquido_cent') if patr_row else 0) or 0)
            delta_patr_cent = valor_patr_cent - int(esperado['liquido_cent'] or 0)
            if ok_patr:
                ok_patr = abs(delta_patr_cent) <= 1
            itens.append({
                'area': 'Patrimônio',
                'reflexo': 'Snapshot patrimonial do mês-base confere com os saldos/ativos/dívidas implantados.' if ok_patr else ('Snapshot patrimonial do mês-base existe, mas diverge da implantação.' if patr_row is not None else 'Implantação patrimonial existe, mas não há snapshot consolidado do mês-base.'),
                'detalhe': (f"{mes_ref} · esperado={_centavos_to_reais(esperado['liquido_cent'], 0.0):.2f} · snapshot={_centavos_to_reais(valor_patr_cent, 0.0):.2f} · delta={_centavos_to_reais(delta_patr_cent, 0.0):.2f}" if patr_row is not None else f"{mes_ref} · esperado={_centavos_to_reais(esperado['liquido_cent'], 0.0):.2f} · sem snapshot"),
                'ok': ok_patr,
                'status': 'OK' if ok_patr else 'REVISAR',
                'impacto': 'Patrimônio líquido pode estar sub ou superavaliado.' if not ok_patr else '—',
                'acao_label': 'Ver patrimônio' if not ok_patr else '—',
                'acao_url': '/patrimonio',
                'acao_tipo': 'link',
            })
            resumo['patrimonio_alertas'] = 0 if ok_patr else 1

        impl_cfg = conn.execute(
            'SELECT conta_principal_id, etapa_contas_concluida FROM implantacao_inicial WHERE usuario_id=?',
            (uid,),
        ).fetchone()
        if impl_cfg and int(impl_cfg['etapa_contas_concluida'] or 0) == 1:
            conta_principal_id = int(impl_cfg['conta_principal_id'] or 0)
            conta_principal_ok = False
            if conta_principal_id > 0:
                conta_principal_ok = bool(conn.execute('SELECT 1 FROM contas WHERE usuario_id=? AND id=?', (uid, conta_principal_id)).fetchone())
            itens.append({
                'area': 'Conta principal',
                'reflexo': 'Conta principal da implantação permanece válida no operacional.' if conta_principal_ok else 'Conta principal da implantação não foi encontrada no operacional atual.',
                'detalhe': f"id={conta_principal_id or '—'}",
                'ok': conta_principal_ok,
                'status': 'OK' if conta_principal_ok else 'REVISAR',
                'impacto': 'Pagamentos automáticos e saldos podem apontar para a conta errada.' if not conta_principal_ok else '—',
                'acao_label': 'Ver contas' if not conta_principal_ok else '—',
                'acao_url': '/conta-cartao',
                'acao_tipo': 'link',
            })

        for item in itens:
            if not item.get('ok'):
                _log.warning('[auditoria] coerencia cruzada revisar uid=%s mes=%s area=%s detalhe=%s', uid, mes_ref, item.get('area'), item.get('detalhe'))
        resumo['coerencia_alertas_total'] = sum(1 for item in itens if not item.get('ok'))
    except Exception as e:
        _log.warning('[auditoria] coerencia cruzada implantação uid=%s mes=%s: %s', uid, mes_ref, e)

    return {'mes_base': mes_base, 'itens': itens, 'resumo': resumo}
