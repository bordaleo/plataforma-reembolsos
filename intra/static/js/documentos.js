// CPF e CNPJ: máscara e conferência dos dígitos, a mesma de intra/documentos.py.
// Desde 2026, as doze primeiras posições do CNPJ também aceitam letras.

function limparDocumento(valor) {
    // "CPF 529.982.247-25" e "CNPJ: 11.222..." colados de um documento: a palavra não faz parte do número.
    return valor.toUpperCase().replace(/^\s*(CPF|CNPJ)[^0-9A-Z]+/, '').replace(/[^0-9A-Z]/g, '').substring(0, 14);
}

// Ao sair do campo, uma letra esbarrada no meio de um CPF certo sai. Durante a digitação não dá para saber:
// pode ser um CNPJ com letras ainda pela metade.
document.addEventListener('blur', function(e) {
    const campo = e.target;
    if (campo.tagName !== 'INPUT' || !/cpf/.test(campo.name) || documentoValido(campo.value)) return;
    const numeros = campo.value.replace(/\D/g, '');
    if (numeros.length === 11 && numeros !== limparDocumento(campo.value) && documentoValido(numeros)) {
        campo.value = aplicarMascaraCPFCNPJ(numeros);
    }
}, true);

function mascaraSomenteCNPJ(valor) {
    const t = limparDocumento(valor);
    let saida = t.substring(0, 2);
    if (t.length > 2) saida += '.' + t.substring(2, 5);
    if (t.length > 5) saida += '.' + t.substring(5, 8);
    if (t.length > 8) saida += '/' + t.substring(8, 12);
    if (t.length > 12) saida += '-' + t.substring(12);
    return saida;
}

// Até 11 números é CPF; com letra ou mais que isso, CNPJ.
function aplicarMascaraCPFCNPJ(valor) {
    const t = limparDocumento(valor);
    if (t.length > 11 || /[A-Z]/.test(t)) return mascaraSomenteCNPJ(t);
    let saida = t.substring(0, 3);
    if (t.length > 3) saida += '.' + t.substring(3, 6);
    if (t.length > 6) saida += '.' + t.substring(6, 9);
    if (t.length > 9) saida += '-' + t.substring(9);
    return saida;
}

function documentoValido(valor) {
    const t = limparDocumento(valor);
    if (/^(.)\1*$/.test(t)) return false;
    const confere = (n, pesos) => {
        const soma = pesos.reduce((total, peso, i) => total + (t.charCodeAt(i) - 48) * peso, 0) % 11;
        return t[n] === String(soma < 2 ? 0 : 11 - soma);
    };
    if (/^\d{11}$/.test(t)) {
        return confere(9, [10, 9, 8, 7, 6, 5, 4, 3, 2]) && confere(10, [11, 10, 9, 8, 7, 6, 5, 4, 3, 2]);
    }
    const pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2];
    return /^[0-9A-Z]{12}\d{2}$/.test(t) && confere(12, pesos.slice(1)) && confere(13, pesos);
}

const DOCUMENTO_INVALIDO = 'CPF ou CNPJ inválido. Confira os números.';

// Agência e conta: só números, e o X que alguns bancos usam como último dígito.
function digitosDoBanco(valor, maximo) {
    return valor.toUpperCase().replace(/[^0-9X]/g, '').replace(/X(?=.)/g, '').substring(0, maximo);
}

// Quem escolhe "Outro" e digita carteira digital passa para a opção da lista, que pede a chave.
function trocarOutroPorCarteira(select, outro) {
    if (!select || !outro) return;
    const conferir = () => {
        if (select.value !== 'Outro' || outro.value.trim().replace(/\s+/g, ' ').toLowerCase() !== 'carteira digital') return;
        select.value = 'Carteira Digital';
        select.dispatchEvent(new Event('change', { bubbles: true }));
    };
    outro.addEventListener('change', conferir);
    conferir();
}
