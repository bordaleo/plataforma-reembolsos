// Máscaras de CPF e CNPJ das telas de cadastro.

function mascaraSomenteCNPJ(value) {
    let numeros = value.replace(/\D/g, '').substring(0, 14);
    if (numeros.length <= 2) return numeros;
    if (numeros.length <= 5) return numeros.substring(0, 2) + '.' + numeros.substring(2);
    if (numeros.length <= 8) return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5);
    if (numeros.length <= 12) return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8);
    return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8, 12) + '-' + numeros.substring(12, 14);
}

function aplicarMascaraCPFCNPJ(value) {
    let numeros = value.replace(/\D/g, '');

    // Pagamento: máscara híbrida (CPF até 11, CNPJ acima)
    if (numeros.length <= 11) {
        if (numeros.length <= 3) return numeros;
        if (numeros.length <= 6) return numeros.substring(0, 3) + '.' + numeros.substring(3);
        if (numeros.length <= 9) return numeros.substring(0, 3) + '.' + numeros.substring(3, 6) + '.' + numeros.substring(6);
        return numeros.substring(0, 3) + '.' + numeros.substring(3, 6) + '.' + numeros.substring(6, 9) + '-' + numeros.substring(9, 11);
    }
    numeros = numeros.substring(0, 14);
    if (numeros.length <= 2) return numeros;
    if (numeros.length <= 5) return numeros.substring(0, 2) + '.' + numeros.substring(2);
    if (numeros.length <= 8) return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5);
    if (numeros.length <= 12) return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8);
    return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8, 12) + '-' + numeros.substring(12, 14);
}
