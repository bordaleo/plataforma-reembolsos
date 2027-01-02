// Tudo aqui é melhoria: sem script, a página inicial aparece inteira e os formulários funcionam.
document.documentElement.classList.add('js');

document.addEventListener('DOMContentLoaded', () => {
    const $ = (s, em = document) => em.querySelector(s);
    const todos = (s, em = document) => [...em.querySelectorAll(s)];
    const foco = (e) => e.focus({ preventScroll: true });

    // Menu do celular: abre e fecha sozinho pelo navegador; aqui, fecha ao escolher, ao sair com Tab e ao alargar
    const menu = $('#menu');
    const abre = $('.abre-menu');
    const fechar = () => { if (menu.matches('.menu:popover-open')) menu.hidePopover(); };
    if (menu.hidePopover) {
        menu.addEventListener('click', (e) => { if (e.target.closest('a')) fechar(); });
        // O botão Menu fecha sozinho: fechar aqui antes faria o clique abrir de novo. Quem sai dele com Tab também fecha
        [menu, abre].forEach((e) => e.addEventListener('focusout', ({ relatedTarget: para }) => {
            if (para && para !== abre && !menu.contains(para)) fechar();
        }));
        matchMedia('(max-width: 900px)').addEventListener('change', fechar);
    }

    // Formulários. Um clique basta. O botão volta a funcionar com a seta de voltar, com Esc, que interrompe o envio,
    // e depois de 20 segundos, para quem parou pelo navegador. O servidor não manda o mesmo pedido duas vezes
    for (const form of todos('form[method="post"]')) {
        const botao = $('button.botao', form), texto = botao.textContent;
        let espera;
        const soltar = () => { clearTimeout(espera); botao.removeAttribute('aria-disabled'); botao.textContent = texto; };
        form.addEventListener('submit', (e) => {
            if (botao.getAttribute('aria-disabled')) return e.preventDefault();
            botao.setAttribute('aria-disabled', 'true');
            botao.textContent = 'Enviando...';
            espera = setTimeout(soltar, 20000);
        });
        addEventListener('pageshow', soltar);
        addEventListener('keydown', (e) => { if (e.key === 'Escape') soltar(); });
    }
    const erro = $('#erro');
    if (erro) {
        history.replaceState(null, '', location.href); // sem isto, voltar depois de corrigir e enviar dá erro no navegador
        erro.focus();
    }

    if (!$('.me')) return; // daqui para baixo, só a página inicial

    todos('.me-desp button, .da-abas button').forEach((b) => { b.disabled = false; });
    const marca = (grupo, b) => grupo.forEach((x) => x.setAttribute('aria-pressed', x === b));

    // Painel do financeiro: troca o corte das barras
    const cortes = todos('[data-corte]');
    cortes.forEach((b) => b.addEventListener('click', () => {
        marca(cortes, b);
        cortes.forEach((c) => { $(`#c-${c.dataset.corte}`).hidden = c !== b; });
    }));

    // Cada despesa mostra o seu comprovante
    const vers = todos('[data-ver]');
    const mostra = (b) => {
        marca(vers, b);
        todos('[data-cp]').forEach((p) => { p.hidden = p.dataset.cp !== b.dataset.ver; });
    };
    vers.forEach((b) => b.addEventListener('click', () => mostra(b)));

    // A mesa de quem decide e o celular da Ana são o mesmo pedido, visto dos dois lados
    const vez = $('#me-vez'), ana = $('#me-ana'), lista = $('#me-desp'), bts = $('#me-bts'), form = $('#me-form'), campo = $('#me-motivo'), aviso = $('#me-erro');
    const f131 = $('#f131'), fSit = $('#f-sit'), fObs = $('#f-obs'), fBt = $('#f-bt');
    let etapa = 'gestor', quem = 'gestor', motivo = '';

    const REJEITA = ['motivo', 'Rejeitar', 'recusar'], DENOVO = ['comeco', 'Ver de novo', 'vazado'];
    const ACOES = { gestor: [REJEITA, ['aprova', 'Aprovar']], financeiro: [REJEITA, ['paga', 'Dar como pago']] };
    // frase da mesa, botões da mesa, [situação, cor, observação, botão] no celular
    const ETAPAS = {
        gestor: () => ['Vez de Bruno, o gestor', ACOES.gestor, ['Aguarda gestor', 'espera', 'Com Bruno Modelo.']],
        financeiro: () => ['Vez de Carla, do financeiro', ACOES.financeiro, ['Aguarda financeiro', 'espera', 'Bruno aprovou. Com Carla Teste.']],
        rejeitado: () => ['Voltou para Ana', [DENOVO], [`Rejeitado pelo ${quem}`, 'nao', `“${motivo}”`, 'Corrigir e reenviar']],
        // Corrigir a despesa desfaz a aprovação do gestor: mesmo rejeitado pelo financeiro, o pedido recomeça por Bruno
        reenviado: () => ['Ana reenviou. Vez de Bruno', ACOES.gestor, ['Aguarda gestor', 'espera', 'Você reenviou. Com Bruno Modelo.']],
        pago: () => ['Carla pagou e registrou', [DENOVO], ['Pago, falta confirmar', 'roxo', 'O dinheiro chegou na conta?', 'Confirmar que recebi']],
        ana: () => ['Ana confirmou. Vez de Bruno', [DENOVO, ['confirma', 'Confirmar']], ['Você confirmou', 'ok', 'Falta Bruno Modelo.']],
        fim: () => ['Pedido concluído', [DENOVO], ['Concluído', 'ok', 'Pago e confirmado pelos dois.']],
    };
    const abreForm = (sim) => { form.hidden = !sim; bts.hidden = lista.hidden = ana.parentElement.hidden = sim; };
    const vai = (nova) => {
        etapa = nova;
        const [frase, botoes, [sit, cor, obs, acao = '']] = ETAPAS[nova]();
        vez.textContent = frase; vez.className = `me-vez ${cor}`;
        ana.textContent = sit[0].toLowerCase() + sit.slice(1); ana.className = cor;
        abreForm(false);
        bts.replaceChildren(...botoes.map(([faz, texto, tipo = '']) => {
            const b = document.createElement('button');
            b.type = 'button'; b.className = `botao ${tipo}`; b.dataset.faz = faz; b.textContent = texto;
            return b;
        }));
        fSit.textContent = sit; fSit.className = `sit ${cor}`;
        fObs.textContent = obs;
        fBt.textContent = acao; fBt.hidden = !acao;
        f131.className = `fone-131 ${cor} mudou`;
        f131.addEventListener('animationend', () => f131.classList.remove('mudou'), { once: true });
        foco(vez);
    };
    const avisar = (texto) => { aviso.textContent = texto; campo.setAttribute('aria-invalid', Boolean(texto)); };
    const conta = $('#me-conta');
    const contar = () => {
        const cheio = campo.value.length >= campo.maxLength;
        conta.textContent = `${campo.value.length} de ${campo.maxLength} letras`;
        avisar('');
        if (cheio) aviso.textContent = 'O texto chegou ao limite deste exemplo.';
    };
    const FAZ = {
        aprova: () => vai('financeiro'),
        paga: () => vai('pago'),
        confirma: () => vai('fim'),
        comeco: () => { mostra(vers[0]); campo.value = campo.defaultValue; vai('gestor'); },
        motivo: () => { contar(); abreForm(true); foco(campo); },
        cancela: () => { abreForm(false); foco($('[data-faz="motivo"]')); },
    };
    $('.me-lado').addEventListener('click', (e) => { const b = e.target.closest('[data-faz]'); if (b) FAZ[b.dataset.faz](); });
    campo.addEventListener('input', contar);
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        motivo = campo.value.trim();
        if (!motivo) { avisar('Escreva o motivo. A pessoa precisa saber o que corrigir.'); foco(campo); return; }
        quem = etapa === 'financeiro' ? 'financeiro' : 'gestor';
        vai('rejeitado');
    });
    fBt.addEventListener('click', () => vai(etapa === 'pago' ? 'ana' : 'reenviado'));
});
