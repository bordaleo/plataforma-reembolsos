// Funções usadas por várias telas.

// Dados que a tela recebeu do servidor (o bloco "dados-da-tela" do HTML).
const TELA = JSON.parse(document.getElementById('dados-da-tela')?.textContent || '{}');

// Todo texto que vem de uma pessoa passa por aqui antes de entrar no HTML.
function escapeHtml(texto) {
    const mapa = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
    return String(texto ?? '').replace(/[&<>"']/g, letra => mapa[letra]);
}

function formatarValor(v) {
    return typeof v === 'number' ? v.toFixed(2).replace('.', ',') : v;
}
