from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Tuple


def _slug(value: Any) -> str:
    s = str(value or '').strip().lower()
    if not s:
        return ''
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    s = s.replace('&', ' e ').replace('+', ' plus ')
    s = s.replace('º', 'o').replace('ª', 'a')
    s = re.sub(r'[\[\]{}()]+', ' ', s)
    s = s.replace('|', ' / ')
    s = re.sub(r'\s*/\s*', ' / ', s)
    s = re.sub(r'\s*-\s*', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _norm_display(value: Any) -> str:
    return ' '.join(str(value or '').strip().split())


_RAW_CATEGORY_ALIASES: Dict[str, Dict[str, str]] = {
    'receita': {},
    'despesa': {},
}


_RAW_SUBCATEGORY_ALIASES: Dict[Tuple[str, str], Dict[str, str]] = {
    ('Receita', 'Salário'): {
        '13o salario': '13º salário',
    },
    ('Receita', 'Freelance / Autônomo'): {
        'aulas particulares': 'Aulas particulares',
    },
    ('Receita', 'Investimentos'): {
        'rendimento poupanca': 'Rendimento poupança',
        'dividendos de acoes': 'Dividendos de ações',
    },
    ('Receita', 'Aluguéis'): {
        'aluguel de temporada airbnb': 'Aluguel de temporada (Airbnb)',
    },
    ('Receita', 'Benefícios'): {
        'auxilio home office': 'Auxílio home office',
        'vale transporte': 'Vale-transporte',
    },
    ('Receita', 'Venda'): {
        'venda de veiculo': 'Venda de veículo',
        'venda de imovel': 'Venda de imóvel',
        'venda de eletronicos': 'Venda de eletrônicos',
    },
    ('Receita', 'Outras Receitas'): {
        'pensao recebida': 'Pensão recebida',
        'restituicao de ir': 'Restituição Imposto de Renda',
    },
    ('Despesa', 'Transporte'): {
        'uber / 99': 'Uber / 99 / Táxi',
        'onibus / metro': 'Ônibus / Metrô / Trem',
        'seguro do carro': 'Seguro do veículo',
        'manutencao veicular': 'Manutenção do veículo',
        'financiamento do carro': 'Financiamento de veículo',
        'multa de transito': 'Multa de trânsito',
    },
    ('Despesa', 'Saúde'): {
        'plano de saude': 'Plano de saúde',
        'consulta medica': 'Consulta médica',
        'farmacia': 'Farmácia / Medicamentos',
        'exame laboratorial': 'Exames laboratoriais',
        'academia / personal': 'Academia / Personal trainer',
    },
    ('Despesa', 'Educação'): {
        'curso online': 'Curso online',
        'material escolar': 'Material escolar',
        'escola particular': 'Escola particular',
        'curso de idioma': 'Curso idiomas',
        'certificacao profissional': 'Certificações profissionais',
    },
    ('Despesa', 'Lazer e Entretenimento'): {
        'parque de diversoes': 'Parque de diversão',
        'hobbies / artesanato': 'Hobbies e artesanato',
        'livros e revistas': 'Livros / Revistas',
    },
    ('Despesa', 'Pets'): {
        'plano de saude pet': 'Plano de saúde pet',
        'pet shop / banho e tosa': 'Banho e tosa',
        'racao': 'Ração e petiscos',
    },
    ('Despesa', 'Filhos'): {
        'material escolar': 'Material escolar',
        'roupas infantis': 'Roupas e calçados infantis',
        'curso extracurricular': 'Atividades extracurriculares',
        'baba / cuidador': 'Babá / Cuidadora',
        'baba / ninera': 'Babá / Cuidadora',
        'fraldas / higiene': 'Fraldas e itens de bebê',
    },
    ('Despesa', 'Beleza e Cuidados Pessoais'): {
        'cabelereiro / barbearia': 'Cabeleireiro / Barbearia',
        'salao de beleza': 'Salão de beleza / Cabeleireiro',
        'barbearia': 'Cabeleireiro / Barbearia',
    },
    ('Despesa', 'Impostos e Taxas'): {
        'imposto de renda': 'Imposto de Renda (IRPF)',
        'tarifa bancaria': 'Taxas bancárias',
        'taxa de servicos bancarios': 'Taxas bancárias',
        'mei / das': 'Simples Nacional / MEI',
    },
    ('Despesa', 'Dívidas e Financiamentos'): {
        'emprestimo pessoal': 'Empréstimo pessoal',
        'cheque especial': 'Cheque especial',
        'financiamento imobiliario': 'Financiamento imobiliário',
    },
    ('Despesa', 'Investimentos e Poupança'): {
        'fundos de investimento': 'Fundo de investimento',
        'previdencia privada pgbl / vgbl': 'Previdência privada',
    },
    ('Despesa', 'Casa e Manutenção'): {
        'eletrodomestico': 'Eletrodomésticos',
        'material de construcao': 'Materiais de construção',
    },
    ('Despesa', 'Eletrônicos e Tecnologia'): {
        'software / licenca': 'Software / Licenças',
        'smartphone': 'Celular / Smartphone',
        'notebook / computador': 'Computador / Notebook',
    },
    ('Despesa', 'Comunicação'): {
        'plano de celular': 'Plano de celular',
        'telefone fixo': 'Telefone fixo',
        'internet residencial': 'Internet',
        'tv por assinatura': 'TV por assinatura',
    },
    ('Despesa', 'Seguros'): {
        'seguro de vida': 'Seguro de vida',
        'seguro residencial': 'Seguro residencial',
        'seguro do carro': 'Seguro do veículo',
        'seguro veicular': 'Seguro do veículo',
        'previdencia privada': 'Previdência privada',
        'seguro viagem': 'Seguro viagem',
    },
    ('Despesa', 'Doações e Presentes'): {
        'presente de aniversario': 'Presente de aniversário',
    },
    ('Despesa', 'Restaurantes e Alimentação Fora'): {
        'happy hour': 'Happy Hour / Bar',
    },
    ('Despesa', 'Viagem'): {
        'passagem aerea': 'Passagem aérea',
        'hotel / pousada': 'Hotel / Hospedagem',
        'hospedagem / hotel': 'Hotel / Hospedagem',
        'aluguel de carro': 'Aluguel de carro',
        'seguro viagem': 'Seguro viagem',
        'cambio / moeda': 'Câmbio / Moeda estrangeira',
        'pacote de viagem': 'Pacote de viagem',
        'passeio turistico': 'Passeio turístico',
    },
}


def _build_alias_map(raw: Dict[str, Dict[str, str]]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for tipo, aliases in raw.items():
        out[_slug(tipo)] = {_slug(k): _norm_display(v) for k, v in aliases.items()}
    return out


def _build_sub_alias_map(raw: Dict[Tuple[str, str], Dict[str, str]]) -> Dict[Tuple[str, str], Dict[str, str]]:
    out: Dict[Tuple[str, str], Dict[str, str]] = {}
    for (tipo, categoria), aliases in raw.items():
        out[(_slug(tipo), _slug(categoria))] = {_slug(k): _norm_display(v) for k, v in aliases.items()}
    return out


_CATEGORY_ALIASES = _build_alias_map(_RAW_CATEGORY_ALIASES)
_SUBCATEGORY_ALIASES = _build_sub_alias_map(_RAW_SUBCATEGORY_ALIASES)


def canonicalize_category_name(tipo: Any, nome: Any) -> str:
    raw = _norm_display(nome)
    if not raw:
        return ''
    return _CATEGORY_ALIASES.get(_slug(tipo), {}).get(_slug(raw), raw)


def category_match_key(tipo: Any, nome: Any) -> Tuple[str, str]:
    canonical = canonicalize_category_name(tipo, nome)
    return _slug(tipo), _slug(canonical)


def canonicalize_subcategory_name(tipo: Any, categoria_nome: Any, nome: Any) -> str:
    raw = _norm_display(nome)
    if not raw:
        return ''
    categoria_canon = canonicalize_category_name(tipo, categoria_nome)
    aliases = _SUBCATEGORY_ALIASES.get((_slug(tipo), _slug(categoria_canon)), {})
    return aliases.get(_slug(raw), raw)


def subcategory_match_key(tipo: Any, categoria_nome: Any, nome: Any) -> Tuple[str, str, str]:
    categoria_canon = canonicalize_category_name(tipo, categoria_nome)
    sub_canon = canonicalize_subcategory_name(tipo, categoria_canon, nome)
    return _slug(tipo), _slug(categoria_canon), _slug(sub_canon)


def refine_seed_catalog(catalog: Dict[str, Dict[str, List[str]]]) -> Dict[str, Dict[str, List[str]]]:
    refined: Dict[str, Dict[str, List[str]]] = {}
    for tipo, categorias in (catalog or {}).items():
        refined_tipo: Dict[str, List[str]] = {}
        order: List[str] = []
        for categoria_nome, subs in (categorias or {}).items():
            categoria_canon = canonicalize_category_name(tipo, categoria_nome)
            if categoria_canon not in refined_tipo:
                refined_tipo[categoria_canon] = []
                order.append(categoria_canon)
            seen_sub: set[str] = {_slug(x) for x in refined_tipo[categoria_canon]}
            for sub in subs or []:
                sub_canon = canonicalize_subcategory_name(tipo, categoria_canon, sub)
                sub_key = _slug(sub_canon)
                if not sub_key or sub_key in seen_sub:
                    continue
                refined_tipo[categoria_canon].append(sub_canon)
                seen_sub.add(sub_key)
        refined[tipo] = {nome: refined_tipo[nome] for nome in order}
    return refined
