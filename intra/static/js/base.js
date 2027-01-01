// Comportamento comum a todas as telas: espera, avisos, janelas e menu.

// A espera cobre o mouse, mas não o teclado: um segundo Enter mandaria o formulário de novo.
// Passados dez segundos vale enviar outra vez: a pessoa pode ter parado uma página que não abria.
let envioLivreEm = 0;
function travarEnvio() {
    if (Date.now() < envioLivreEm) return false;
    envioLivreEm = Date.now() + 10000;
    return true;
}

function showLoading(mensagem = 'Carregando...') {
    document.getElementById('loading-text').textContent = mensagem;
    document.getElementById('loading-overlay').classList.add('active');
}

function hideLoading() {
    envioLivreEm = 0;
    document.getElementById('loading-overlay').classList.remove('active');
}

function abrirJanela(id) {
    const janela = document.getElementById(id);
    if (!janela.classList.contains('aberto')) janela.voltarPara = document.activeElement;
    janela.classList.add('aberto');
    const campos = [...janela.querySelectorAll('input:not([type="hidden"]), textarea, select')].filter(c => c.offsetParent);
    (campos[0] || janela.querySelector('button'))?.focus({ preventScroll: true });
}

function fecharJanela(janela) {
    if (!janela?.classList.contains('aberto')) return;
    janela.classList.remove('aberto');
    janela.voltarPara?.focus?.({ preventScroll: true });
    janela.dispatchEvent(new Event('fechou'));
}

function avisar(tipo, titulo, mensagem, fecharEm) {
    const popup = document.getElementById('aviso-popup');
    popup.dataset.tipo = tipo;
    document.getElementById('aviso-titulo').textContent = titulo;
    document.getElementById('aviso-texto').textContent = mensagem;
    abrirJanela('aviso-popup');
    clearTimeout(popup.relogio);
    if (fecharEm) popup.relogio = setTimeout(() => fecharJanela(popup), fecharEm);
}

// O que deu certo aparece num canto: não prende o teclado nem espera um OK.
function avisarNoCanto(mensagem, ms) {
    const aviso = document.getElementById('aviso-rapido');
    aviso.hidden = false;
    aviso.onclick = () => { aviso.hidden = true; };
    // O texto entra depois de o elemento aparecer, para o leitor de tela anunciar.
    setTimeout(() => { aviso.textContent = mensagem; }, 50);
    clearTimeout(aviso.relogio);
    aviso.relogio = setTimeout(() => { aviso.hidden = true; aviso.textContent = ''; }, ms);
}
const showSuccess = (mensagem, ms = 7000) => avisarNoCanto(mensagem, Math.max(ms, 7000));
const showInfo = (mensagem, fecharEm = 8000) => avisar('info', 'Aviso', mensagem, fecharEm); // 0 fica até a pessoa fechar
const showError = mensagem => avisar('error', 'Não deu certo', mensagem);

document.addEventListener('click', e => {
    const janela = e.target.closest('.modal-overlay');
    if (janela && (e.target === janela || e.target.closest('[data-fechar]'))) fecharJanela(janela);

    document.querySelectorAll('.topo details[open]').forEach(menu => {
        if (!menu.contains(e.target)) menu.open = false;
    });

    const link = e.target.closest('a[href]');
    const sai = link && !link.target && !link.hasAttribute('download') && !('noLoading' in link.dataset)
        && !/^(#|https?:|mailto:)/.test(link.getAttribute('href'));
    if (sai && !e.defaultPrevented && !e.ctrlKey && !e.metaKey && !e.shiftKey) showLoading('Carregando página...');
});

// Tab não sai da janela aberta, e Esc a fecha.
document.addEventListener('keydown', e => {
    const abertas = [...document.querySelectorAll('.modal-overlay.aberto')];
    const janela = document.querySelector('#aviso-popup.aberto') || abertas.at(-1);
    const menu = document.querySelector('.topo details[open]');
    if (!janela && menu && e.key === 'Escape') {
        menu.open = false;
        menu.querySelector('summary').focus();
    }
    if (!janela) return;
    if (e.key === 'Escape') fecharJanela(janela);
    if (e.key !== 'Tab') return;
    const campos = [...janela.querySelectorAll('a[href], button, input, select, textarea')]
        .filter(campo => !campo.disabled && campo.offsetParent);
    const [primeiro, ultimo] = [campos[0], campos.at(-1)];
    if (!janela.contains(document.activeElement) || document.activeElement === (e.shiftKey ? primeiro : ultimo)) {
        e.preventDefault();
        (e.shiftKey ? ultimo : primeiro)?.focus();
    }
});

// data-confirmar pergunta antes de enviar; data-no-loading não mostra a espera.
document.addEventListener('submit', e => {
    const form = e.target;
    if (e.defaultPrevented) return;
    const comEspera = !('noLoading' in form.dataset);
    if (comEspera && Date.now() < envioLivreEm) {
        e.preventDefault();
        return;
    }
    if (form.dataset.confirmar && !confirm(form.dataset.confirmar)) {
        e.preventDefault();
        return;
    }
    if (!comEspera) return;
    travarEnvio();
    showLoading(form.dataset.carregando || 'Processando...');
});

// O navegador pode voltar a uma tela que ficou parada na espera.
window.addEventListener('pageshow', hideLoading);
window.addEventListener('error', hideLoading);

window.addEventListener('load', () => {
    const mensagens = [...document.querySelectorAll('#mensagens li')];
    if (!mensagens.length) return;
    const tem = tipo => mensagens.some(m => m.dataset.tipo.includes(tipo));
    const texto = mensagens.map(m => m.textContent).join('\n');
    if (tem('error') || tem('warning')) showError(texto);
    else if (tem('fica')) showInfo(texto, 0); // espera a pessoa fechar
    else (tem('success') ? showSuccess : showInfo)(texto);
});

(function () {
    const botao = document.getElementById('mobile-menu-toggle');
    const menu = document.getElementById('sidebar');
    const fundo = document.getElementById('mobile-menu-overlay');
    const mudar = aberto => {
        menu.classList.toggle('active', aberto);
        fundo.classList.toggle('active', aberto);
        botao.setAttribute('aria-expanded', aberto);
    };
    botao.addEventListener('click', () => mudar(!menu.classList.contains('active')));
    fundo.addEventListener('click', () => mudar(false));
    document.addEventListener('keydown', e => {
        if (e.key !== 'Escape' || !menu.classList.contains('active')) return;
        mudar(false);
        botao.focus();
    });
})();
