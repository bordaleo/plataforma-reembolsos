// Tudo aqui é melhoria: sem script, a página inicial aparece inteira e os formulários funcionam.
document.documentElement.classList.add('js');

document.addEventListener('DOMContentLoaded', () => {
    const $ = (s, em = document) => em.querySelector(s);
    const todos = (s, em = document) => [...em.querySelectorAll(s)];
    const foco = (e) => e.focus({ preventScroll: true });
    const estreita = matchMedia('(max-width: 900px)');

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
        estreita.addEventListener('change', fechar);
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

    if (!$('.pa')) return; // daqui para baixo, só a página inicial

    // Como funciona: o passo tocado abre o palco; o botão da tela leva o pedido adiante
    const palco = $('.pa-l'), passos = todos('[data-passo]');
    const vai = (n) => passos.forEach((li) => {
        const on = +li.dataset.passo === n;
        li.classList.toggle('on', on);
        $('.pa-b', li).setAttribute('aria-expanded', on);
    });
    const toca = (n, leva) => {
        palco.classList.add('toque'); // só se move depois do primeiro toque
        vai(n);
        const b = $('.pa-b', passos[n - 1]);
        if (leva) foco(b);
        if (estreita.matches && b.getBoundingClientRect().top < 0) b.scrollIntoView();
    };
    todos('[data-ir]').forEach((b) => b.addEventListener('click', () => toca(+b.dataset.ir)));
    todos('[data-segue]').forEach((b) => b.addEventListener('click', () => toca(+b.dataset.segue, true)));
    // As fotos dos outros passos só são pedidas quando alguém chega perto
    ['pointerover', 'focusin'].forEach((ev) => palco.addEventListener(ev, () => todos('.pa-f').forEach((f) => { f.loading = 'eager'; }), { once: true }));
    vai(1);

    // Fila do gestor. Cada pedido tem a sua decisão; a do #131 aparece também no celular da Ana
    const fila = todos('.ge-fila > li'), papeis = todos('[data-cp]'), VARIOS = ['alm', 'oni', 'tax'];
    const ESTADOS = {
        espera: ['Aguarda gestor', 'espera', 'está com Bruno, o gestor.'],
        aprovado: ['Aguarda financeiro', 'espera', 'está com o financeiro.'],
        rejeitado: ['Rejeitado pelo gestor', 'nao', 'voltou, com o motivo por escrito.'],
    };
    const estadoDe = (li) => li.dataset.estado || 'espera';
    const situar = (e, estado) => { e.textContent = ESTADOS[estado][0]; e.className = `sit ${ESTADOS[estado][1]}`; };
    const parte = (li, nome) => {
        todos('[data-parte]', li).forEach((p) => { p.hidden = p.dataset.parte !== nome; });
        return $(`[data-parte="${nome}"]`, li);
    };
    const vista = (li) => {
        $('#ge-quem').textContent = `O que ${li.dataset.quem} vê agora:`;
        $('#ge-estado').textContent = ESTADOS[estadoDe(li)][2];
        $('#ge-ana').hidden = li !== fila[0];
    };
    const mostrarPapel = (qual) => {
        papeis.forEach((p) => { p.hidden = p.dataset.cp !== qual; });
        $('#ge-prova').classList.toggle('varios', VARIOS.includes(qual));
    };
    // Em tela estreita o papel fica dentro do pedido aberto, junto dos botões; na larga, ao lado da fila
    const umaColuna = matchMedia('(max-width: 1100px)');
    const porPapel = () => (umaColuna.matches ? $('.ge-fila > .on .ge-abre') : $('.ge')).prepend($('#ge-prova'));
    const marcar = (li) => {
        fila.forEach((l) => { l.classList.toggle('on', l === li); $('.ge-linha', l).setAttribute('aria-expanded', l === li); });
        mostrarPapel($('[data-ver][aria-pressed="true"]', li).dataset.ver);
        vista(li);
        porPapel();
    };
    // O pedido de cima fecha e puxa a página: a linha tocada fica onde estava, e o próximo pedido vem para o alto
    const abrir = (li, aoAlto) => {
        const topo = () => $('.ge-linha', li).getBoundingClientRect().top;
        const alvo = aoAlto ? 16 : topo();
        marcar(li);
        if (umaColuna.matches) scrollBy({ top: topo() - alvo, behavior: 'instant' });
    };
    const outroEsperando = (li) => fila.find((l) => l !== li && estadoDe(l) === 'espera');
    const fone = $('#fone131'), foneCorrige = $('#fone-corrige'), foneVer = $('#fone-ver');
    const mudar = (li, estado, obs) => {
        li.dataset.estado = estado;
        situar($('.sit', li), estado);
        const n = fila.filter((l) => estadoDe(l) === 'espera').length;
        $('#ge-conta').textContent = n ? `${n} aguardando` : 'Nenhum aguardando';
        fila.forEach((l) => { $('[data-faz="proximo"]', l).hidden = !outroEsperando(l); });
        if (li.classList.contains('on')) vista(li);
        if (li !== fila[0]) return;
        situar($('.sit', fone), estado);
        $('.fone-obs', fone).textContent = obs;
        foneCorrige.hidden = estado !== 'rejeitado';
        fone.className = `fone-131${estado === 'espera' ? '' : ` ${estado}`}`;
    };
    fila.forEach((li, i) => {
        $('.ge-abre', li).append($('#decisao').content.cloneNode(true));
        const campo = $('input', li), aviso = $('.errorlist', li), registro = $('.ge-reg', li);
        campo.id = `motivo-${i}`; aviso.id = `motivo-${i}-erro`;
        $('label', li).htmlFor = campo.id;
        campo.setAttribute('aria-describedby', aviso.id);
        campo.value = li.dataset.motivo || '';
        const avisar = (texto) => { aviso.textContent = texto; campo.setAttribute('aria-invalid', Boolean(texto)); };
        campo.addEventListener('input', () => avisar(''));
        const registrar = (estado, frase, obs) => {
            mudar(li, estado, obs);
            registro.textContent = frase;
            parte(li, 'feito').className = `ge-feito ${estado}`;
            foco(registro);
        };
        const faz = {
            aprova: () => registrar('aprovado', 'Aprovado por Bruno Modelo, 23/12 às 10:42.', 'Com o financeiro. Bruno já aprovou.'),
            motivo: () => { avisar(''); parte(li, 'motivo'); foco(campo); },
            cancela: () => foco($('[data-faz="motivo"]', parte(li, 'escolha'))),
            recomeca: () => {
                fila.forEach((l) => { mudar(l, 'espera', 'Com Bruno Modelo'); parte(l, 'escolha'); $('input', l).value = l.dataset.motivo || ''; });
                abrir(fila[0], true);
                foco($('[data-faz="aprova"]', fila[0]));
            },
            proximo: () => { const p = outroEsperando(li); if (p) { abrir(p, true); foco($('.ge-linha', p)); } },
        };
        li.addEventListener('click', (e) => {
            const b = e.target.closest('button');
            if (!b) return;
            if (b.classList.contains('ge-linha')) abrir(li);
            else if (b.dataset.ver) { todos('[data-ver]', li).forEach((x) => x.setAttribute('aria-pressed', x === b)); mostrarPapel(b.dataset.ver); }
            else if (b.dataset.faz) faz[b.dataset.faz]();
        });
        $('form', li).addEventListener('submit', (e) => {
            e.preventDefault();
            const motivo = campo.value.trim();
            if (!motivo) { avisar('Escreva o motivo. A pessoa precisa saber o que corrigir.'); foco(campo); return; }
            registrar('rejeitado', `Rejeitado por Bruno Modelo, 23/12 às 10:42. “${motivo}”`, `“${motivo}”`);
        });
    });

    todos('.ge-fila button').forEach((b) => { b.disabled = false; });
    marcar(fila[0]);
    umaColuna.addEventListener('change', porPapel);

    // Celular da Ana: corrigir devolve o #131 para a fila do gestor
    foneVer.addEventListener('click', () => {
        const despesas = $('#fone-desp'), abre = despesas.hidden;
        despesas.hidden = !abre;
        foneVer.setAttribute('aria-expanded', abre);
        foneVer.firstElementChild.textContent = abre ? 'Fechar' : 'Ver';
    });
    foneCorrige.addEventListener('click', () => {
        mudar(fila[0], 'espera', 'Corrigido e reenviado. Com Bruno Modelo.');
        parte(fila[0], 'escolha');
        foco(foneVer);
    });
    todos('[data-pronto]').forEach((b) => b.addEventListener('click', () => {
        if (b.getAttribute('aria-disabled')) return;
        const li = b.closest('li');
        b.textContent = b.dataset.pronto;
        b.setAttribute('aria-disabled', 'true');
        b.className = 'foi';
        $('.fone-obs', li).textContent = b.dataset.obs;
        if (b.dataset.sit) situar($('.sit', li), b.dataset.sit);
    }));
});
