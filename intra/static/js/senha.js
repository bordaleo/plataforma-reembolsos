document.querySelectorAll('.password-toggle').forEach(botao => botao.addEventListener('click', () => {
    const campo = document.getElementById(botao.dataset.target);
    const mostrar = campo.type === 'password';
    campo.type = mostrar ? 'text' : 'password';
    botao.textContent = mostrar ? 'Esconder' : 'Mostrar';
}));
