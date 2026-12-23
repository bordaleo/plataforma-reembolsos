// Apresenta os cartões da tela, um por vez. Só começa quando a pessoa clica.
document.getElementById('iniciar-tour-btn').addEventListener('click', () => {
    const passos = [...document.querySelectorAll('.action-card')].map(cartao => ({
        element: cartao,
        title: escapeHtml(cartao.dataset.tourTitle),
        intro: escapeHtml(cartao.dataset.tourText),
    }));
    introJs().setOptions({
        steps: passos,
        showBullets: false,
        showProgress: true,
        nextLabel: 'Próximo',
        prevLabel: 'Anterior',
        doneLabel: 'Terminar',
    }).start();
});
