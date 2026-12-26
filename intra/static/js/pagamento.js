// Janela que agenda o pagamento ou marca como pago.
const formPagamento = document.getElementById('form-pagamento');

// Quem e quanto, lidos da linha da tabela.
function resumoDaLinha(linha) {
    return `${linha.querySelector('.btn-link').textContent.trim()}, ${linha.querySelector('td.valor').textContent.trim()}`;
}

function abrirPagamento({ titulo, acao, ids = [], versoes = '', data = '', resumo = '' }) {
    document.getElementById('pagamento-titulo').textContent = titulo;
    formPagamento.reset();
    const texto = document.getElementById('pagamento-resumo');
    texto.textContent = resumo;
    texto.hidden = !resumo;
    formPagamento.action = acao;
    formPagamento.ids_csv.value = ids.join(',');
    formPagamento.versoes.value = versoes;
    formPagamento.data_pagamento.value = data;
    formPagamento.data_pagamento.disabled = false;
    const hoje = new Date();
    hoje.setMinutes(hoje.getMinutes() - hoje.getTimezoneOffset());
    formPagamento.data_pagamento.min = hoje.toISOString().slice(0, 10);
    abrirJanela('janela-pagamento');
}

formPagamento.marcar_como_pago.addEventListener('change', e => {
    formPagamento.data_pagamento.disabled = e.target.checked;
});

document.querySelectorAll('.js-pagar').forEach(botao => botao.addEventListener('click', () => {
    const { pk, data } = botao.dataset;
    const versao = botao.dataset.versao || TELA.versoes?.[pk];
    const voltar = encodeURIComponent(location.pathname + location.search);
    abrirPagamento({ titulo: `Pagamento do pedido #${pk}`, acao: `/reembolso/${pk}/programar-pagamento/?next=${voltar}`, versoes: `${pk}:${versao}`, data, resumo: resumoDaLinha(botao.closest('tr')) });
}));
