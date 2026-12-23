// "Até" não pode ser antes de "Desde".
(function () {
    const inicio = document.getElementById('data_inicio');
    const fim = document.getElementById('data_fim');
    const limitar = () => { fim.min = inicio.value; };
    inicio.addEventListener('change', limitar);
    limitar();
})();
