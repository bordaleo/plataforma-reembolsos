// O recibo ao lado do formulário. Só lê os campos: quem calcula, confere e envia é o reembolso.js.
(function () {
    const form = document.getElementById('form-reembolso');
    const itens = document.getElementById('linhas-container');
    const linhas = document.getElementById('recibo-linhas');
    const destino = document.getElementById('recibo-destino');
    const falta = document.getElementById('recibo-falta');
    const area = document.getElementById('recibo-area');
    let ultimo = '';

    function ler(linha) {
        const valor = nome => linha.querySelector(`[name^="${nome}_"]`)?.value.trim() || '';
        const tipo = linha.querySelector('select[name^="tipo_despesa_"]');
        const anexo = linha.querySelector('input[type="file"]');
        const semAnexo = anexo && anexo.required && !anexo.files.length && !anexo.hasAttribute('data-anexo-oculto');
        const tipoEscolhido = tipo?.value ? tipo.selectedOptions[0].textContent : '';
        // Linha ainda em branco não cobra o comprovante.
        const comecou = tipoEscolhido || valor('descricao') || valor('valor');
        return { nome: valor('descricao') || tipoEscolhido || 'Nova despesa', preco: valor('valor') || '0,00', falta: Boolean(comecou && semAnexo) };
    }

    function desenhar() {
        const lidos = [...itens.querySelectorAll('.linha-despesa')].map(ler);
        const semAnexo = lidos.filter(i => i.falta).length;
        const html = lidos.map(i => `<li><span class="nome" title="${escapeHtml(i.nome)}">${escapeHtml(i.nome)}</span><span class="preco">${escapeHtml(i.preco)}</span>${i.falta ? '<small class="falta">Falta o comprovante</small>' : ''}</li>`).join('');
        if (html !== ultimo) linhas.innerHTML = ultimo = html;
        const aviso = !semAnexo ? '' : semAnexo === 1 ? 'Falta 1 comprovante' : `Faltam ${semAnexo} comprovantes`;
        // Só mexe quando a contagem muda: o leitor de tela não repete a cada tecla.
        if (falta.textContent !== aviso) falta.innerHTML = aviso && `<button type="button" class="btn-link">${aviso}</button>`;
        document.getElementById('contador-itens').textContent = lidos.length === 1 ? '1 despesa' : `${lidos.length} despesas`;
        area.textContent = [form.centro_custo.value, area.dataset.hoje, lidos.length > 1 && `${lidos.length} despesas`].filter(Boolean).join(', ');
        document.getElementById('total-celular').textContent = document.getElementById('valor-total').textContent;
        marcarSobra();
        if (destino) {
            const gestor = form.nome_gestor;
            destino.textContent = gestor.value.trim() && gestor.checkValidity()
                ? `Vai para ${gestor.value.trim()} e depois para o financeiro.`
                : 'Vai para seu gestor e depois para o financeiro.';
        }
    }

    // A lista esmaece no fim enquanto houver despesa abaixo.
    function marcarSobra() {
        linhas.classList.toggle('tem-mais', linhas.scrollHeight - linhas.scrollTop - linhas.clientHeight > 4);
    }
    linhas.addEventListener('scroll', marcarSobra, { passive: true });
    window.addEventListener('resize', marcarSobra);

    // Leva à primeira despesa sem comprovante.
    falta.addEventListener('click', () => {
        const linha = [...itens.querySelectorAll('.linha-despesa')].find(l => ler(l).falta);
        if (!linha) return;
        linha.scrollIntoView({ block: 'center' });
        linha.querySelector('input[type="file"]').focus({ preventScroll: true, focusVisible: true });
    });

    // Um desenho por quadro, mesmo que vários campos mudem juntos.
    let marcado = false;
    function pedir() {
        if (marcado) return;
        marcado = true;
        requestAnimationFrame(() => { marcado = false; desenhar(); });
    }

    form.addEventListener('input', pedir);
    form.addEventListener('change', pedir);
    // Despesa nova ou retirada, comprovante trocado e valor calculado por km não avisam por evento.
    new MutationObserver(pedir).observe(itens, { childList: true, subtree: true });
    new MutationObserver(pedir).observe(document.getElementById('valor-total'), { childList: true, characterData: true, subtree: true });
    document.getElementById('modal-deslocamento')?.addEventListener('fechou', pedir);
    window.addEventListener('pageshow', pedir);
    desenhar();
})();
