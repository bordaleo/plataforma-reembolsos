// O segundo clique cancelaria a resposta do primeiro: o código já estaria gasto, ou os códigos de reserva não apareceriam.
let enviado = false;
document.addEventListener('submit', e => {
    if (enviado) e.preventDefault();
    enviado = true;
});
window.addEventListener('pageshow', () => { enviado = false; });
