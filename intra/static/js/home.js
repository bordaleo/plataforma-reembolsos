// Apresenta os cartões da tela, um por vez. Só começa quando a pessoa clica.
(function () {
    const cartoes = [...document.querySelectorAll('.action-card')];
    const janela = document.getElementById('janela-tour');
    const elemento = id => document.getElementById(`tour-${id}`);
    let passo = 0;

    function mostrar(numero) {
        if (numero === cartoes.length) {
            fecharJanela(janela);
            return;
        }
        passo = numero;
        const cartao = cartoes[passo];
        cartoes.forEach(c => c.classList.toggle('em-destaque', c === cartao));
        cartao.scrollIntoView({ block: 'center' });
        elemento('titulo').textContent = cartao.dataset.tourTitle;
        elemento('texto').textContent = cartao.dataset.tourText;
        elemento('passo').textContent = `${passo + 1} de ${cartoes.length}`;
        elemento('anterior').disabled = passo === 0;
        elemento('proximo').textContent = passo === cartoes.length - 1 ? 'Terminar' : 'Próximo';
    }

    document.getElementById('iniciar-tour-btn').addEventListener('click', () => {
        abrirJanela('janela-tour');
        mostrar(0);
        elemento('proximo').focus();
    });
    elemento('anterior').addEventListener('click', () => mostrar(passo - 1));
    elemento('proximo').addEventListener('click', () => mostrar(passo + 1));
    janela.addEventListener('fechou', () => cartoes.forEach(c => c.classList.remove('em-destaque')));
})();
