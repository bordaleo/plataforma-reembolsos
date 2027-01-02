// Controle PF / PJ: nome completo vs razão social
(function() {
    const tipoPessoa = document.getElementById('id_tipo_pessoa');
    const pfFields = document.getElementById('pf-fields');
    const pjFields = document.getElementById('pj-fields');
    const nomeHidden = document.getElementById('id_nome_solicitante');
    const nomePf = document.getElementById('id_nome_solicitante_pf');
    const nomePj = document.getElementById('id_nome_solicitante_pj');
    const form = document.querySelector('form');

    function syncFromHidden() {
        const valor = nomeHidden ? (nomeHidden.value || '') : '';
        if (nomePf) nomePf.value = valor;
        if (nomePj) nomePj.value = valor;
    }

    function syncToHidden() {
        if (!nomeHidden || !tipoPessoa) return;
        if (tipoPessoa.value === 'PJ' && nomePj) {
            nomeHidden.value = nomePj.value.trim();
        } else if (tipoPessoa.value === 'PF' && nomePf) {
            nomeHidden.value = nomePf.value.trim();
        }
    }

    function atualizarTipoPessoa() {
        const tipo = tipoPessoa ? tipoPessoa.value : '';
        if (pfFields) pfFields.style.display = tipo === 'PF' ? 'block' : 'none';
        if (pjFields) pjFields.style.display = tipo === 'PJ' ? 'block' : 'none';
        syncToHidden();
    }

    if (tipoPessoa) {
        syncFromHidden();
        atualizarTipoPessoa();
        tipoPessoa.addEventListener('change', atualizarTipoPessoa);
        window.addEventListener('pageshow', atualizarTipoPessoa); // O botão Voltar devolve o que foi escolhido, mas não mostra os campos.
    }
    if (nomePf) nomePf.addEventListener('input', syncToHidden);
    if (nomePj) nomePj.addEventListener('input', syncToHidden);
    if (form) {
        form.addEventListener('submit', function() {
            syncToHidden();
        });
    }
})();

// Controle de exibição dos campos baseado na forma de pagamento
(function() {
    const formaPagamento = document.getElementById('id_forma_pagamento');
    const pixFields = document.getElementById('pix-fields');
    const transferenciaFields = document.getElementById('transferencia-fields');

    function atualizarCampos() {
        const forma = formaPagamento.value;
        if (forma === 'PIX') {
            pixFields.style.display = 'block';
            transferenciaFields.style.display = 'none';
        } else if (forma === 'TRANSFERENCIA') {
            pixFields.style.display = 'none';
            transferenciaFields.style.display = 'block';
        } else {
            pixFields.style.display = 'none';
            transferenciaFields.style.display = 'none';
        }
    }

    formaPagamento.addEventListener('change', atualizarCampos);
    window.addEventListener('pageshow', atualizarCampos);
    // Inicializar ao carregar
    atualizarCampos();
})();

// Função para aplicar máscara de CPF ou CNPJ conforme tipo de pessoa
(function() {
    function atualizarLabelsDocumento() {
        // Dados de pagamento sempre aceitam CPF ou CNPJ
        const labelTexto = 'CPF/CNPJ';
        const placeholder = 'CPF ou CNPJ';

        ['id_cpf_pix', 'id_cpf_transferencia'].forEach(function(fieldId) {
            const input = document.getElementById(fieldId);
            if (!input) return;
            const label = document.querySelector('label[for="' + fieldId + '"]');
            if (label) {
                const required = label.querySelector('.required');
                label.childNodes[0].textContent = labelTexto + ' ';
                if (!required) {
                    const span = document.createElement('span');
                    span.className = 'required';
                    span.textContent = '*';
                    label.appendChild(span);
                }
            }
            input.placeholder = placeholder;
        });
    }

    const cpfPix = document.getElementById('id_cpf_pix');
    const cpfTransf = document.getElementById('id_cpf_transferencia');
    const cnpjEmpresa = document.getElementById('id_cnpj');

    if (cpfPix) {
        cpfPix.addEventListener('input', function(e) {
            e.target.value = aplicarMascaraCPFCNPJ(e.target.value);
        });
    }

    if (cpfTransf) {
        cpfTransf.addEventListener('input', function(e) {
            e.target.value = aplicarMascaraCPFCNPJ(e.target.value);
        });
    }

    if (cnpjEmpresa) {
        cnpjEmpresa.addEventListener('input', function(e) {
            e.target.value = mascaraSomenteCNPJ(e.target.value);
        });
    }

    atualizarLabelsDocumento();
})();

// Atualizar campos hidden quando selecionar banco e controlar Carteira Digital
(function() {
    const formaPagamento = document.getElementById('id_forma_pagamento');
    const bancoPixSelect = document.getElementById('id_banco_pix_select');
    const bancoPixHidden = document.getElementById('id_banco_pix');
    const bancoTransfSelect = document.getElementById('id_banco_transf_select');
    const bancoHidden = document.getElementById('id_banco');

    function atualizarCamposCarteiraDigital(isCarteiraDigital) {
        const agenciaGroup = document.getElementById('agencia-conta-group');
        const contaTipoGroup = document.getElementById('conta-tipo-group');
        const contaNumeroGroup = document.getElementById('conta-numero-group');
        const carteiraDigitalGroup = document.getElementById('carteira-digital-group');

        if (isCarteiraDigital) {
            if (agenciaGroup) agenciaGroup.style.display = 'none';
            if (contaTipoGroup) contaTipoGroup.style.display = 'none';
            if (contaNumeroGroup) contaNumeroGroup.style.display = 'none';
            if (carteiraDigitalGroup) carteiraDigitalGroup.style.display = 'block';
        } else {
            if (agenciaGroup) agenciaGroup.style.display = 'block';
            if (contaTipoGroup) contaTipoGroup.style.display = 'block';
            if (contaNumeroGroup) contaNumeroGroup.style.display = 'block';
            if (carteiraDigitalGroup) carteiraDigitalGroup.style.display = 'none';
        }
    }

    function atualizarCampoOutroPix() {
        const bancoPixOutroGroup = document.getElementById('banco-pix-outro-group');
        const bancoPixOutro = document.getElementById('banco_pix_outro');
        const isOutro = bancoPixSelect && bancoPixSelect.value === 'Outro';

        if (bancoPixOutroGroup) {
            bancoPixOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (bancoPixOutro) {
            if (isOutro && formaPagamento.value === 'PIX') {
                bancoPixOutro.setAttribute('required', 'required');
            } else {
                bancoPixOutro.removeAttribute('required');
            }
            if (!isOutro) bancoPixOutro.value = '';
        }
    }

    function atualizarCampoOutroTransf() {
        const bancoTransfOutroGroup = document.getElementById('banco-transf-outro-group');
        const bancoTransfOutro = document.getElementById('banco_transf_outro');
        const isOutro = bancoTransfSelect && bancoTransfSelect.value === 'Outro';

        if (bancoTransfOutroGroup) {
            bancoTransfOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (bancoTransfOutro) {
            if (isOutro && formaPagamento.value === 'TRANSFERENCIA') {
                bancoTransfOutro.setAttribute('required', 'required');
            } else {
                bancoTransfOutro.removeAttribute('required');
            }
            if (!isOutro) bancoTransfOutro.value = '';
        }
    }

    if (bancoPixSelect && bancoPixHidden) {
        formaPagamento.addEventListener('change', atualizarCampoOutroPix);
        const escolherBancoPix = function() {
            atualizarCampoOutroPix();
            const bancoPixOutro = document.getElementById('banco_pix_outro');
            if (bancoPixSelect.value === 'Outro' && bancoPixOutro) {
                bancoPixHidden.value = bancoPixOutro.value.trim() || '';
            } else {
                bancoPixHidden.value = bancoPixSelect.value;
            }
        };
        bancoPixSelect.addEventListener('change', escolherBancoPix);
        window.addEventListener('pageshow', escolherBancoPix); // o Voltar não devolve o campo escondido

        const bancoPixOutro = document.getElementById('banco_pix_outro');
        if (bancoPixOutro) {
            // Depois de uma recusa, o nome digitado volta no campo escondido.
            if (bancoPixSelect.value === 'Outro' && bancoPixHidden.value !== 'Outro') bancoPixOutro.value = bancoPixHidden.value;
            bancoPixOutro.addEventListener('input', function() {
                if (bancoPixSelect && bancoPixSelect.value === 'Outro') {
                    bancoPixHidden.value = this.value.trim();
                }
            });
        }
        atualizarCampoOutroPix();
    }

    if (bancoTransfSelect && bancoHidden) {
        formaPagamento.addEventListener('change', atualizarCampoOutroTransf);
        const escolherBancoTransf = function() {
            atualizarCampoOutroTransf();
            const bancoTransfOutro = document.getElementById('banco_transf_outro');
            if (bancoTransfSelect.value === 'Outro' && bancoTransfOutro) {
                bancoHidden.value = bancoTransfOutro.value.trim() || '';
            } else {
                bancoHidden.value = bancoTransfSelect.value;
            }
            atualizarCamposCarteiraDigital(bancoTransfSelect.value === 'Carteira Digital');
        };
        bancoTransfSelect.addEventListener('change', escolherBancoTransf);
        window.addEventListener('pageshow', escolherBancoTransf);

        const bancoTransfOutro = document.getElementById('banco_transf_outro');
        if (bancoTransfOutro) {
            if (bancoTransfSelect.value === 'Outro' && bancoHidden.value !== 'Outro') bancoTransfOutro.value = bancoHidden.value;
            bancoTransfOutro.addEventListener('input', function() {
                if (bancoTransfSelect && bancoTransfSelect.value === 'Outro') {
                    bancoHidden.value = this.value.trim();
                }
            });
        }

        atualizarCampoOutroTransf();
        atualizarCamposCarteiraDigital(bancoTransfSelect.value === 'Carteira Digital');
        trocarOutroPorCarteira(bancoTransfSelect, bancoTransfOutro);
    }
})();

// Máscaras para Agência e Conta
(function() {
    const agenciaInput = document.getElementById('id_agencia');
    const contaInput = document.getElementById('id_conta_numero');

    if (agenciaInput) {
        agenciaInput.addEventListener('input', function(e) {
            e.target.value = digitosDoBanco(e.target.value, 5);
        });
    }

    if (contaInput) {
        contaInput.addEventListener('input', function(e) {
            e.target.value = digitosDoBanco(e.target.value, 13);
        });
    }
})();
