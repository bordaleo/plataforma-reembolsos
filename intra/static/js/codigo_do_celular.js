// O segundo clique cancelaria a resposta do primeiro: o código já estaria gasto, ou os códigos de reserva não apareceriam.
// Passados dez segundos vale clicar de novo: a pessoa pode ter parado uma página que não abria.
let livreEm = 0;
document.addEventListener('submit', e => {
    if (Date.now() < livreEm) e.preventDefault();
    else livreEm = Date.now() + 10000;
});
window.addEventListener('pageshow', () => { livreEm = 0; });
