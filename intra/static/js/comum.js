// Funções usadas por várias telas.

// Dados que a tela recebeu do servidor (o bloco "dados-da-tela" do HTML).
const TELA = JSON.parse(document.getElementById('dados-da-tela')?.textContent || '{}');

// Todo texto que vem de uma pessoa passa por aqui antes de entrar no HTML.
function escapeHtml(texto) {
    const mapa = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
    return String(texto ?? '').replace(/[&<>"']/g, letra => mapa[letra]);
}

// 1234.5 vira "1.234,50".
function formatarValor(valor) {
    return Number(valor || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function etiqueta(situacao) {
    return `<span class="etiqueta etiqueta-${escapeHtml(situacao.cor)}">${escapeHtml(situacao.nome)}</span>`;
}
