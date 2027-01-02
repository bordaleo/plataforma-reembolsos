// Aprovar e rejeitar, um pedido ou vários marcados.
(function () {
    const caixas = [...document.querySelectorAll('.check-item')];
    const marcarTodos = document.getElementById('check-todos-pagina');
    const formRejeitar = document.getElementById('form-rejeitar');
    const marcados = () => caixas.filter(c => c.checked).map(c => c.value);
    const nome = pk => caixas.find(c => c.value === pk)?.dataset.label || `#${pk}`;

    // A soma do que está marcado, lida da própria tabela.
    const centavos = c => Number(c.closest('tr').querySelector('td.valor').textContent.replace(/\D/g, ''));

    const somar = escolhidas => `R$ ${formatarValor(escolhidas.reduce((s, c) => s + centavos(c), 0) / 100)}`;

    function atualizar() {
        const total = marcados().length;
        caixas.forEach(c => c.closest('tr').classList.toggle('selecionada', c.checked));
        if (!marcarTodos) return;
        marcarTodos.checked = total > 0 && total === caixas.length;
        marcarTodos.indeterminate = total > 0 && total < caixas.length;
        document.getElementById('lote-texto').classList.toggle('tem-marcados', total > 0);
        document.getElementById('lote-texto').textContent = total
            ? `${total} marcado${total > 1 ? 's' : ''}, ${somar(caixas.filter(c => c.checked))}`
            : 'Marque os pedidos para decidir vários de uma vez.';
        ['aprovar', 'rejeitar'].forEach(acao => {
            document.getElementById(`btn-${acao}-selecionados`).disabled = !total;
        });
    }

    // O que a tela mostrava de cada pedido: se ele mudou desde então, o servidor não aprova.
    const versoes = ids => ids.map(pk => `${pk}:${TELA.versoes[pk]}`).join(',');

    function aprovar(ids) {
        const titulo = ids.length > 1 ? `Aprovar ${ids.length} pedidos` : `Aprovar o pedido #${ids[0]}`;
        if (TELA.financeiro) {
            const acao = ids.length > 1 ? TELA.urlLote : `/reembolso/${ids[0]}/programar-pagamento/`;
            const escolhidas = caixas.filter(c => ids.includes(c.value));
            const resumo = ids.length > 1 ? `Total: ${somar(escolhidas)}` : resumoDaLinha(escolhidas[0].closest('tr'));
            abrirPagamento({ titulo, acao, ids, versoes: versoes(ids), resumo });
            return;
        }
        if (!travarEnvio()) return; // form.submit() não passa pelo tratador de envio de base.js
        const form = document.getElementById('form-aprovar');
        form.action = ids.length === 1 ? `/reembolso/${ids[0]}/decidir/` : TELA.urlLote;
        form.ids_csv.value = ids.join(',');
        form.versoes.value = versoes(ids);
        showLoading('Aprovando...');
        form.submit();
    }

    function rejeitar(ids) {
        const varios = ids.length > 1;
        document.getElementById('rejeitar-titulo').textContent = varios
            ? `Rejeitar ${ids.length} pedidos` : `Rejeitar o pedido #${ids[0]}`;
        formRejeitar.action = varios ? TELA.urlLote : `/reembolso/${ids[0]}/decidir/`;
        formRejeitar.ids_csv.value = ids.join(',');
        document.getElementById('rejeitar-motivos').innerHTML = ids.map(pk => {
            const campo = varios ? `motivo_${pk}` : 'motivo_rejeicao';
            return `<div class="form-group"><label for="${campo}">Motivo ${varios ? escapeHtml(nome(pk)) : ''}</label>
                <textarea id="${campo}" name="${campo}" rows="${varios ? 2 : 4}" maxlength="500" required></textarea></div>`;
        }).join('');
        abrirJanela('janela-rejeitar');
    }

    const decidir = { aprovar, rejeitar };

    // Com vários marcados, o botão de um pedido pode ter sido clicado por engano: a tela pergunta.
    function perguntar(acao, pk) {
        const ids = marcados();
        if (ids.length < 2) {
            decidir[acao]([pk]);
            return;
        }
        const verbo = acao === 'aprovar' ? 'Aprovar' : 'Rejeitar';
        document.getElementById('escolha-titulo').textContent = verbo;
        document.getElementById('escolha-texto').textContent = `Há ${ids.length} pedidos marcados. O que você quer fazer?`;
        const opcoes = { 'escolha-um': [`Só o #${pk}`, [pk]], 'escolha-marcados': [`${verbo} os ${ids.length} marcados`, ids] };
        Object.entries(opcoes).forEach(([id, [texto, escolhidos]]) => {
            const botao = document.getElementById(id);
            botao.textContent = texto;
            botao.onclick = () => {
                fecharJanela(document.getElementById('janela-escolha'));
                decidir[acao](escolhidos);
            };
        });
        abrirJanela('janela-escolha');
    }

    formRejeitar.addEventListener('submit', e => {
        const vazio = [...formRejeitar.querySelectorAll('textarea')].find(campo => !campo.value.trim());
        if (!vazio) return;
        e.preventDefault();
        vazio.value = '';
        vazio.reportValidity();
    });
    document.querySelectorAll('.js-decidir').forEach(botao => {
        botao.addEventListener('click', () => perguntar(botao.dataset.acao, botao.dataset.pk));
    });
    // Quem abriu o pedido para conferir decide ali mesmo, sem procurar a linha de novo.
    const rodape = document.getElementById('detalhe-decidir');
    document.addEventListener('click', e => {
        const alvo = e.target.closest('.js-ver');
        if (!alvo) return;
        rodape.dataset.pk = alvo.dataset.pk;
        rodape.hidden = !caixas.some(c => c.value === alvo.dataset.pk);
    });
    rodape.addEventListener('click', e => {
        const { acao } = e.target.dataset;
        if (!acao) return;
        fecharJanela(document.getElementById('janela-detalhe'));
        perguntar(acao, rodape.dataset.pk);
    });
    caixas.forEach(c => c.addEventListener('change', atualizar));
    marcarTodos?.addEventListener('change', () => {
        caixas.forEach(c => { c.checked = marcarTodos.checked; });
        atualizar();
    });
    ['aprovar', 'rejeitar'].forEach(acao => {
        document.getElementById(`btn-${acao}-selecionados`)?.addEventListener('click', () => decidir[acao](marcados()));
    });
    atualizar();
})();
