"""Lojas que bloqueiam leitura automática das páginas (Magalu, Casas Bahia).

O app não abre essas páginas nem tenta contornar o bloqueio. O preço vem do Google Shopping
(SerpApi), na descoberta: no cadastro e na redescoberta semanal.
"""


def readable() -> bool:
    """Diz se o app pode abrir a página dessas lojas.

    Returns:
        Sempre False: o preço dessas lojas vem só da busca do Google Shopping.
    """
    return False
