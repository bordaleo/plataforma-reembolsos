// Controle de modo edição/visualização - Dados de Acesso
(function() {
    const btnEditar = document.getElementById('btn-editar-acesso');
    const btnCancelar = document.getElementById('btn-cancelar-acesso');
    const viewMode = document.getElementById('view-mode-acesso');
    const editMode = document.getElementById('edit-mode-acesso');

    const hasAcessoFormErrors = !!document.querySelector('#edit-mode-acesso .errorlist');
    if (hasAcessoFormErrors) {
        if (viewMode) viewMode.classList.add('hidden');
        if (editMode) editMode.classList.add('active');
        if (btnEditar) btnEditar.style.display = 'none';
    } else {
        if (viewMode) viewMode.classList.remove('hidden');
        if (editMode) editMode.classList.remove('active');
        if (btnEditar) btnEditar.style.display = 'block';
    }

    if (btnEditar && btnCancelar && viewMode && editMode) {
        btnEditar.addEventListener('click', function() {
            viewMode.classList.add('hidden');
            editMode.classList.add('active');
            btnEditar.style.display = 'none';
        });

        btnCancelar.addEventListener('click', function() {
            viewMode.classList.remove('hidden');
            editMode.classList.remove('active');
            btnEditar.style.display = 'block';
        });
    }
})();

// Controle PF / PJ em Dados de Acesso
(function() {
    const tipoPessoa = document.getElementById('id_tipo_pessoa');
    const pfFields = document.getElementById('pf-fields-acesso');
    const pjFields = document.getElementById('pj-fields-acesso');
    const nomeHidden = document.getElementById('id_nome_solicitante');
    const nomePf = document.getElementById('id_nome_solicitante_pf');
    const nomePj = document.getElementById('id_nome_solicitante_pj');
    const cnpjEmpresa = document.getElementById('id_cnpj');
    const form = document.getElementById('edit-mode-acesso');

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
    }
    if (nomePf) nomePf.addEventListener('input', syncToHidden);
    if (nomePj) nomePj.addEventListener('input', syncToHidden);
    if (cnpjEmpresa) {
        cnpjEmpresa.addEventListener('input', function(e) {
            e.target.value = mascaraSomenteCNPJ(e.target.value);
        });
        if (cnpjEmpresa.value) {
            cnpjEmpresa.value = mascaraSomenteCNPJ(cnpjEmpresa.value);
        }
    }
    if (form) {
        form.addEventListener('submit', function() {
            syncToHidden();
        });
    }
})();

// Controle de modo edição/visualização - Dados de Pagamento
(function() {
    const btnEditar = document.getElementById('btn-editar');
    const btnCancelar = document.getElementById('btn-cancelar');
    const viewMode = document.getElementById('view-mode');
    const editMode = document.getElementById('edit-mode');

    // Por padrão, abrir em modo visualização.
    // Só manter em edição quando houver erro de validação no formulário de pagamento.
    const hasPaymentFormErrors = !!document.querySelector('#edit-mode .errorlist');
    if (hasPaymentFormErrors) {
        if (viewMode) viewMode.classList.add('hidden');
        if (editMode) editMode.classList.add('active');
        if (btnEditar) btnEditar.style.display = 'none';
    } else {
        if (viewMode) viewMode.classList.remove('hidden');
        if (editMode) editMode.classList.remove('active');
        if (btnEditar) btnEditar.style.display = 'block';
    }

    if (btnEditar && btnCancelar && viewMode && editMode) {
        btnEditar.addEventListener('click', function() {
            viewMode.classList.add('hidden');
            editMode.classList.add('active');
            btnEditar.style.display = 'none';
            // Salvar valores originais ao entrar em modo de edição
            if (typeof window.salvarValoresOriginaisPerfil === 'function') {
                window.salvarValoresOriginaisPerfil();
            }
        });

        btnCancelar.addEventListener('click', function() {
            // A função de restaurar valores já está no código de validação
            viewMode.classList.remove('hidden');
            editMode.classList.remove('active');
            btnEditar.style.display = 'block';
        });
    }
})();

// Controle de exibição dos campos baseado na forma de pagamento
(function() {
    const formaPagamento = document.getElementById('id_forma_pagamento');
    const pixFields = document.getElementById('pix-fields');
    const transferenciaFields = document.getElementById('transferencia-fields');
    const bancoPixHidden = document.getElementById('id_banco_pix');
    const bancoTransfHidden = document.getElementById('id_banco');

    function atualizarCampos() {
        const forma = formaPagamento.value;
        if (forma === 'PIX') {
            pixFields.style.display = 'block';
            transferenciaFields.style.display = 'none';
            // Limpar campos hidden de transferência
            if (bancoTransfHidden) bancoTransfHidden.value = '';
        } else if (forma === 'TRANSFERENCIA') {
            pixFields.style.display = 'none';
            transferenciaFields.style.display = 'block';
            // Limpar campos hidden de PIX
            if (bancoPixHidden) bancoPixHidden.value = '';
        } else {
            pixFields.style.display = 'none';
            transferenciaFields.style.display = 'none';
        }
    }

    if (formaPagamento) {
        formaPagamento.addEventListener('change', atualizarCampos);
        // Inicializar ao carregar
        atualizarCampos();
    }
})();

// Função para aplicar máscara de CPF ou CNPJ nos dados de pagamento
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

    atualizarLabelsDocumento();
})();

// Atualizar campos hidden quando selecionar banco e controlar Carteira Digital
(function() {
    const bancoPixSelect = document.getElementById('id_banco_pix_select');
    const bancoPixHidden = document.getElementById('id_banco_pix');
    const bancoTransfSelect = document.getElementById('id_banco_transf_select');
    const bancoTransfHidden = document.getElementById('id_banco');

    // Função para atualizar campos quando Carteira Digital é selecionado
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

    // Função para atualizar campo "Outro" para banco PIX
    function atualizarCampoOutroPix() {
        const bancoPixOutroGroup = document.getElementById('banco-pix-outro-group');
        const bancoPixOutro = document.getElementById('banco_pix_outro');
        const isOutro = bancoPixSelect && bancoPixSelect.value === 'Outro';

        if (bancoPixOutroGroup) {
            bancoPixOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (bancoPixOutro) {
            if (isOutro) {
                bancoPixOutro.setAttribute('required', 'required');
            } else {
                bancoPixOutro.removeAttribute('required');
                bancoPixOutro.value = '';
            }
        }
    }

    // Função para atualizar campo "Outro" para banco Transferência
    function atualizarCampoOutroTransf() {
        const bancoTransfOutroGroup = document.getElementById('banco-transf-outro-group');
        const bancoTransfOutro = document.getElementById('banco_transf_outro');
        const isOutro = bancoTransfSelect && bancoTransfSelect.value === 'Outro';

        if (bancoTransfOutroGroup) {
            bancoTransfOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (bancoTransfOutro) {
            if (isOutro) {
                bancoTransfOutro.setAttribute('required', 'required');
            } else {
                bancoTransfOutro.removeAttribute('required');
                bancoTransfOutro.value = '';
            }
        }
    }

    // Atualizar campos hidden quando o select de banco PIX mudar
    if (bancoPixSelect && bancoPixHidden) {
        bancoPixSelect.addEventListener('change', function() {
            atualizarCampoOutroPix();
            const bancoPixOutro = document.getElementById('banco_pix_outro');
            if (this.value === 'Outro' && bancoPixOutro) {
                // Se for "Outro", usar o valor digitado
                bancoPixHidden.value = bancoPixOutro.value.trim() || '';
            } else {
                bancoPixHidden.value = this.value;
            }
        });

        // Atualizar campo hidden quando digitar no campo "Outro" PIX
        const bancoPixOutro = document.getElementById('banco_pix_outro');
        if (bancoPixOutro) {
            bancoPixOutro.addEventListener('input', function() {
                if (bancoPixSelect && bancoPixSelect.value === 'Outro') {
                    bancoPixHidden.value = this.value.trim();
                }
            });
        }

        // Estado inicial: se select estiver em "Outro", preencher campo "Nome do Banco" com o valor salvo
        atualizarCampoOutroPix();
        (function preencherOutroPixInicial() {
            if (bancoPixSelect.value === 'Outro') {
                const outro = document.getElementById('banco_pix_outro');
                if (outro && bancoPixHidden && bancoPixHidden.value) {
                    outro.value = bancoPixHidden.value;
                }
            }
        })();
    }

    // Atualizar campos hidden quando o select de banco Transferência mudar
    if (bancoTransfSelect && bancoTransfHidden) {
        bancoTransfSelect.addEventListener('change', function() {
            atualizarCampoOutroTransf();
            const bancoTransfOutro = document.getElementById('banco_transf_outro');
            if (this.value === 'Outro' && bancoTransfOutro) {
                // Se for "Outro", usar o valor digitado
                bancoTransfHidden.value = bancoTransfOutro.value.trim() || '';
            } else {
                bancoTransfHidden.value = this.value;
            }
            // Se for Carteira Digital, mostrar/ocultar campos apropriados
            atualizarCamposCarteiraDigital(this.value === 'Carteira Digital');
        });

        // Atualizar campo hidden quando digitar no campo "Outro" Transferência
        const bancoTransfOutro = document.getElementById('banco_transf_outro');
        if (bancoTransfOutro) {
            bancoTransfOutro.addEventListener('input', function() {
                if (bancoTransfSelect && bancoTransfSelect.value === 'Outro') {
                    bancoTransfHidden.value = this.value.trim();
                }
            });
        }

        // Verificar estado inicial
        atualizarCampoOutroTransf();

        // Verificar se já é Carteira Digital ao carregar
        if (bancoTransfSelect.value === 'Carteira Digital') {
            atualizarCamposCarteiraDigital(true);
            // Preencher campo carteira digital com valor de conta_numero se existir
            const contaNumero = document.getElementById('id_conta_numero');
            const carteiraDigital = document.getElementById('id_carteira_digital');
            if (contaNumero && contaNumero.value && carteiraDigital) {
                carteiraDigital.value = contaNumero.value;
            }
        }

        // Estado inicial: se select estiver em "Outro", preencher campo "Nome do Banco" com o valor salvo
        (function preencherOutroTransfInicial() {
            if (bancoTransfSelect.value === 'Outro') {
                const outro = document.getElementById('banco_transf_outro');
                if (outro && bancoTransfHidden && bancoTransfHidden.value) {
                    outro.value = bancoTransfHidden.value;
                }
            }
        })();
    }

    // Máscaras para Agência e Conta
    (function() {
        const agenciaInput = document.getElementById('id_agencia');
        const contaInput = document.getElementById('id_conta_numero');

        function aplicarMascaraAgencia(value) {
            let numeros = value.replace(/\D/g, '');
            if (numeros.length > 5) {
                numeros = numeros.substring(0, 5);
            }
            return numeros;
        }

        function aplicarMascaraConta(value) {
            let numeros = value.replace(/\D/g, '');
            if (numeros.length > 13) {
                numeros = numeros.substring(0, 13);
            }
            return numeros;
        }

        if (agenciaInput) {
            agenciaInput.addEventListener('input', function(e) {
                e.target.value = aplicarMascaraAgencia(e.target.value);
            });
        }

        if (contaInput) {
            contaInput.addEventListener('input', function(e) {
                e.target.value = aplicarMascaraConta(e.target.value);
            });
        }
    })();
})();

// Funcionalidade de mostrar/ocultar senha
(function() {
    const passwordToggles = document.querySelectorAll('.password-toggle');

    passwordToggles.forEach(function(toggle) {
        toggle.addEventListener('click', function() {
            const targetId = this.getAttribute('data-target');
            const passwordInput = document.getElementById(targetId);
            const toggleIcon = this.querySelector('.toggle-icon');

            if (passwordInput) {
                if (passwordInput.type === 'password') {
                    passwordInput.type = 'text';
                    toggleIcon.textContent = '👁‍🗨';
                    this.setAttribute('title', 'Ocultar senha');
                    this.setAttribute('aria-label', 'Ocultar senha');
                } else {
                    passwordInput.type = 'password';
                    toggleIcon.textContent = '👁';
                    this.setAttribute('title', 'Mostrar senha');
                    this.setAttribute('aria-label', 'Mostrar senha');
                }
            }
        });
    });
})();

// Validação do formulário antes de enviar e controle de alterações
(function() {
    const form = document.getElementById('edit-mode');
    if (!form) return;

    // Salvar valores originais do formulário
    let valoresOriginais = {};
    let formularioAlterado = false;
    let formularioSendoEnviado = false; // Flag para indicar que o formulário está sendo enviado

    function salvarValoresOriginais() {
        const campos = form.querySelectorAll('input, select');
        campos.forEach(function(campo) {
            if (campo.type !== 'hidden' || campo.id === 'id_banco_pix' || campo.id === 'id_banco') {
                valoresOriginais[campo.id] = campo.value;
            }
        });
    }

    // Tornar a função acessível globalmente para o botão editar
    window.salvarValoresOriginaisPerfil = salvarValoresOriginais;

    function verificarAlteracoes() {
        const campos = form.querySelectorAll('input, select');
        formularioAlterado = false;

        campos.forEach(function(campo) {
            if (campo.type !== 'hidden' || campo.id === 'id_banco_pix' || campo.id === 'id_banco') {
                const valorOriginal = valoresOriginais[campo.id] || '';
                if (campo.value !== valorOriginal) {
                    formularioAlterado = true;
                }
            }
        });

        return formularioAlterado;
    }

    function restaurarValoresOriginais() {
        Object.keys(valoresOriginais).forEach(function(id) {
            const campo = document.getElementById(id);
            if (campo) {
                campo.value = valoresOriginais[id] || '';
            }
        });
        formularioAlterado = false;
    }

    // Salvar valores originais ao carregar
    salvarValoresOriginais();

    // Detectar alterações nos campos - usar a mesma variável para evitar duplicação
    const todosCampos = form.querySelectorAll('input, select');
    todosCampos.forEach(function(campo) {
        campo.addEventListener('input', function() {
            verificarAlteracoes();
        });
        campo.addEventListener('change', function() {
            verificarAlteracoes();
        });
    });

    // Avisar ao sair da página se houver alterações não salvas
    // Mas não avisar se o formulário está sendo enviado
    window.addEventListener('beforeunload', function(e) {
        // Não avisar se o formulário está sendo enviado
        if (formularioSendoEnviado) {
            return;
        }

        if (verificarAlteracoes()) {
            e.preventDefault();
            e.returnValue = 'Você tem alterações não salvas. Deseja realmente sair?';
            return e.returnValue;
        }
    });

    // Restaurar valores ao cancelar
    const btnCancelar = document.getElementById('btn-cancelar');
    if (btnCancelar) {
        // Remover listener anterior se existir
        const novoBtnCancelar = btnCancelar.cloneNode(true);
        btnCancelar.parentNode.replaceChild(novoBtnCancelar, btnCancelar);

        novoBtnCancelar.addEventListener('click', function(e) {
            e.preventDefault();
            if (verificarAlteracoes()) {
                if (confirm('Você tem alterações não salvas. Deseja realmente cancelar?')) {
                    restaurarValoresOriginais();
                    // Atualizar campos hidden também
                    const bancoPixSelect = document.getElementById('id_banco_pix_select');
                    const bancoPixHidden = document.getElementById('id_banco_pix');
                    const bancoTransfSelect = document.getElementById('id_banco_transf_select');
                    const bancoTransfHidden = document.getElementById('id_banco');

                    if (bancoPixSelect && bancoPixHidden) {
                        const bancoPixOutro = document.getElementById('banco_pix_outro');
                        if (bancoPixSelect.value === 'Outro' && bancoPixOutro && bancoPixOutro.value.trim()) {
                            bancoPixHidden.value = bancoPixOutro.value.trim();
                        } else if (bancoPixSelect.value !== 'Outro') {
                            bancoPixHidden.value = bancoPixSelect.value;
                        }
                    }
                    if (bancoTransfSelect && bancoTransfHidden) {
                        const bancoTransfOutro = document.getElementById('banco_transf_outro');
                        if (bancoTransfSelect.value === 'Outro' && bancoTransfOutro && bancoTransfOutro.value.trim()) {
                            bancoTransfHidden.value = bancoTransfOutro.value.trim();
                        } else if (bancoTransfSelect.value !== 'Outro') {
                            bancoTransfHidden.value = bancoTransfSelect.value;
                        }
                    }

                    // Voltar para modo de visualização
                    const viewMode = document.getElementById('view-mode');
                    const editMode = document.getElementById('edit-mode');
                    const btnEditar = document.getElementById('btn-editar');

                    if (viewMode) viewMode.classList.remove('hidden');
                    if (editMode) editMode.classList.remove('active');
                    if (btnEditar) btnEditar.style.display = 'block';
                }
            } else {
                // Sem alterações, apenas voltar para modo de visualização
                const viewMode = document.getElementById('view-mode');
                const editMode = document.getElementById('edit-mode');
                const btnEditar = document.getElementById('btn-editar');

                if (viewMode) viewMode.classList.remove('hidden');
                if (editMode) editMode.classList.remove('active');
                if (btnEditar) btnEditar.style.display = 'block';
            }
        });
    }

    // Função para remover mensagens de erro anteriores
    function limparErros() {
        const errorLists = form.querySelectorAll('.errorlist');
        errorLists.forEach(function(errorList) {
            errorList.remove();
        });
        const errorFields = form.querySelectorAll('.error-field');
        errorFields.forEach(function(field) {
            field.classList.remove('error-field');
        });
    }

    // Função para exibir erro em um campo
    function exibirErro(campo, mensagem) {
        const formGroup = campo.closest('.form-group');
        if (!formGroup) return;

        // Remover erro anterior deste campo
        const errorListAnterior = formGroup.querySelector('.errorlist');
        if (errorListAnterior) {
            errorListAnterior.remove();
        }

        // Adicionar classe de erro ao campo
        campo.classList.add('error-field');

        // Criar elemento de erro
        const errorList = document.createElement('ul');
        errorList.className = 'errorlist';
        const errorItem = document.createElement('li');
        errorItem.textContent = mensagem;
        errorList.appendChild(errorItem);

        // Inserir após o campo
        campo.parentNode.insertBefore(errorList, campo.nextSibling);
    }

    // Função para validar CPF/CNPJ
    function validarCPFCNPJ(valor) {
        const numeros = valor.replace(/\D/g, '');
        return numeros.length === 11 || numeros.length === 14;
    }

    // Função principal de validação
    function validarFormulario() {
        limparErros();
        let temErros = false;

        const formaPagamento = document.getElementById('id_forma_pagamento').value;

        if (!formaPagamento) {
            exibirErro(document.getElementById('id_forma_pagamento'), 'Este campo é obrigatório.');
            temErros = true;
        }

        if (formaPagamento === 'PIX') {
            const bancoPixSelect = document.getElementById('id_banco_pix_select');
            const chavePix = document.getElementById('id_chave_pix');
            const cpfPix = document.getElementById('id_cpf_pix');

            if (!bancoPixSelect || !bancoPixSelect.value || bancoPixSelect.value.trim() === '' || bancoPixSelect.value === 'Selecione...') {
                exibirErro(bancoPixSelect, 'Este campo é obrigatório.');
                temErros = true;
            } else if (bancoPixSelect.value === 'Outro') {
                const bancoPixOutro = document.getElementById('banco_pix_outro');
                if (!bancoPixOutro || !bancoPixOutro.value.trim()) {
                    exibirErro(bancoPixOutro, 'Por favor, digite o nome do banco.');
                    temErros = true;
                }
            }

            if (!chavePix.value.trim()) {
                exibirErro(chavePix, 'Este campo é obrigatório.');
                temErros = true;
            }

            if (!cpfPix.value.trim()) {
                exibirErro(cpfPix, 'Este campo é obrigatório.');
                temErros = true;
            } else if (!validarCPFCNPJ(cpfPix.value)) {
                exibirErro(cpfPix, 'CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                temErros = true;
            }
        } else if (formaPagamento === 'TRANSFERENCIA') {
            const bancoTransfSelect = document.getElementById('id_banco_transf_select');
            const bancoTransfHidden = document.getElementById('id_banco');
            const agencia = document.getElementById('id_agencia');
            const contaTipo = document.getElementById('id_conta_tipo');
            const contaNumero = document.getElementById('id_conta_numero');
            const cpfTransferencia = document.getElementById('id_cpf_transferencia');
            const carteiraDigital = document.getElementById('id_carteira_digital');

            const bancoSelecionado = (bancoTransfSelect ? bancoTransfSelect.value.trim() : '') ||
                                    (bancoTransfHidden ? bancoTransfHidden.value.trim() : '');
            const isCarteiraDigital = bancoSelecionado === 'Carteira Digital';

            if (!bancoSelecionado || bancoSelecionado === '' || bancoSelecionado === 'Selecione...') {
                exibirErro(bancoTransfSelect || bancoTransfHidden, 'Este campo é obrigatório.');
                temErros = true;
            } else if (bancoTransfSelect && bancoTransfSelect.value === 'Outro') {
                const bancoTransfOutro = document.getElementById('banco_transf_outro');
                if (!bancoTransfOutro || !bancoTransfOutro.value.trim()) {
                    exibirErro(bancoTransfOutro, 'Por favor, digite o nome do banco.');
                    temErros = true;
                }
            }

            if (isCarteiraDigital) {
                // Para Carteira Digital, validar apenas o campo de chave
                if (!carteiraDigital || !carteiraDigital.value.trim()) {
                    exibirErro(carteiraDigital, 'Este campo é obrigatório.');
                    temErros = true;
                }
            } else {
                // Para banco tradicional, validar agência, conta e CPF
                if (!agencia.value.trim()) {
                    exibirErro(agencia, 'Este campo é obrigatório.');
                    temErros = true;
                } else {
                    // Validar formato da agência: 4 a 5 dígitos (com ou sem hífen)
                    const agenciaNumeros = agencia.value.replace(/\D/g, '');
                    if (agenciaNumeros.length < 4 || agenciaNumeros.length > 5) {
                        exibirErro(agencia, 'Agência deve ter 4 a 5 dígitos.');
                        temErros = true;
                    }
                }

                if (!contaTipo.value.trim()) {
                    exibirErro(contaTipo, 'Este campo é obrigatório.');
                    temErros = true;
                }

                if (!contaNumero.value.trim()) {
                    exibirErro(contaNumero, 'Este campo é obrigatório.');
                    temErros = true;
                } else {
                    // Validar formato da conta: 5 a 13 dígitos (com ou sem hífen)
                    const contaNumeros = contaNumero.value.replace(/\D/g, '');
                    if (contaNumeros.length < 5 || contaNumeros.length > 13) {
                        exibirErro(contaNumero, 'Conta deve ter 5 a 13 dígitos.');
                        temErros = true;
                    }
                }
            }

            if (!cpfTransferencia.value.trim()) {
                exibirErro(cpfTransferencia, 'Este campo é obrigatório.');
                temErros = true;
            } else if (!validarCPFCNPJ(cpfTransferencia.value)) {
                exibirErro(cpfTransferencia, 'CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                temErros = true;
            }
        }

        return !temErros;
    }

    // Interceptar submit do formulário
    form.addEventListener('submit', function(e) {
        // Atualizar campos hidden antes de validar
        const bancoPixSelect = document.getElementById('id_banco_pix_select');
        const bancoPixHidden = document.getElementById('id_banco_pix');
        const bancoPixOutro = document.getElementById('banco_pix_outro');
        const bancoTransfSelect = document.getElementById('id_banco_transf_select');
        const bancoTransfHidden = document.getElementById('id_banco');
        const bancoTransfOutro = document.getElementById('banco_transf_outro');

        if (bancoPixSelect && bancoPixHidden) {
            if (bancoPixSelect.value === 'Outro' && bancoPixOutro && bancoPixOutro.value.trim()) {
                // Se for "Outro" e tiver valor digitado, usar o valor digitado
                bancoPixHidden.value = bancoPixOutro.value.trim();
            } else if (bancoPixSelect.value !== 'Outro') {
                // Se não for "Outro", usar o valor do select
                bancoPixHidden.value = bancoPixSelect.value;
            }
        }
        if (bancoTransfSelect && bancoTransfHidden) {
            if (bancoTransfSelect.value === 'Outro' && bancoTransfOutro && bancoTransfOutro.value.trim()) {
                // Se for "Outro" e tiver valor digitado, usar o valor digitado
                bancoTransfHidden.value = bancoTransfOutro.value.trim();
            } else if (bancoTransfSelect.value !== 'Outro') {
                // Se não for "Outro", usar o valor do select
                bancoTransfHidden.value = bancoTransfSelect.value;
            }
        }

        if (!validarFormulario()) {
            e.preventDefault();
            e.stopPropagation();

            // Ocultar loading se estiver visível
            const loadingOverlay = document.getElementById('loading-overlay');
            if (loadingOverlay) {
                loadingOverlay.style.display = 'none';
            }

            // Garantir que o formulário permaneça em modo de edição
            const viewMode = document.getElementById('view-mode');
            const editMode = document.getElementById('edit-mode');
            const btnEditar = document.getElementById('btn-editar');

            if (viewMode) viewMode.classList.add('hidden');
            if (editMode) editMode.classList.add('active');
            if (btnEditar) btnEditar.style.display = 'none';

            // Scroll para o primeiro erro
            const primeiroErro = form.querySelector('.errorlist');
            if (primeiroErro) {
                primeiroErro.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }

            return false;
        } else {
            // Se a validação passou, copiar valor de carteira digital para conta_numero se necessário
            const carteiraDigital = document.getElementById('id_carteira_digital');
            const contaNumero = document.getElementById('id_conta_numero');

            if (bancoTransfHidden && bancoTransfHidden.value === 'Carteira Digital' && carteiraDigital && contaNumero) {
                contaNumero.value = carteiraDigital.value;
            }

            // Marcar que o formulário está sendo enviado
            formularioSendoEnviado = true;

            // Mostrar loading manualmente
            const submitBtn = form.querySelector('button[type="submit"]');
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = 'Salvando...';
            }

            // Atualizar valores originais imediatamente para evitar o aviso
            salvarValoresOriginais();
        }
    });

    // Remover erros quando o usuário começar a digitar
    todosCampos.forEach(function(campo) {
        campo.addEventListener('input', function() {
            this.classList.remove('error-field');
            const formGroup = this.closest('.form-group');
            if (formGroup) {
                const errorList = formGroup.querySelector('.errorlist');
                if (errorList) {
                    errorList.remove();
                }
            }
        });

        campo.addEventListener('change', function() {
            this.classList.remove('error-field');
            const formGroup = this.closest('.form-group');
            if (formGroup) {
                const errorList = formGroup.querySelector('.errorlist');
                if (errorList) {
                    errorList.remove();
                }
            }
        });
    });
})();
