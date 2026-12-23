(function() {
    var container = document.getElementById('linhas-container');
    var btnAdd = document.getElementById('btn-add-linha');
    var centroCusto = document.getElementById('centro_custo');
    var tiposDespesa = TELA.tiposDespesa;
    var tiposDespesaFlags = TELA.tiposDespesaFlags;
    var codigosDespesa = TELA.codigosDespesa;
    var codigosPorPrograma = TELA.codigosPorPrograma;
    var aprovadorInput = document.getElementById('nome_gestor');
    var emailUsuarioLogado = TELA.email;
    var count = 1;

    function tipoExigeKm(codigo) {
        if (Object.prototype.hasOwnProperty.call(tiposDespesaFlags, codigo)) {
            return !!tiposDespesaFlags[codigo].exige_km;
        }
        return codigo === 'DESLOCAMENTO';
    }
    function tipoAnexoOpcional(codigo) {
        if (Object.prototype.hasOwnProperty.call(tiposDespesaFlags, codigo)) {
            return !!tiposDespesaFlags[codigo].anexo_opcional;
        }
        return codigo === 'PASSAGENS';
    }
    function aplicarAnexoOpcional(linha, codigo) {
        var inputAnexo = linha.querySelector('input[name^="anexo_"]');
        var asteriscoAnexo = linha.querySelector('.anexo-required');
        if (!inputAnexo) return;
        if (tipoAnexoOpcional(codigo)) {
            inputAnexo.removeAttribute('required');
            if (asteriscoAnexo) asteriscoAnexo.style.display = 'none';
        } else {
            inputAnexo.setAttribute('required', 'required');
            if (asteriscoAnexo) asteriscoAnexo.style.display = 'inline';
        }
    }

    // Função para obter data máxima (hoje) no formato YYYY-MM-DD
    function obterDataMaxima() {
        var hoje = new Date();
        var ano = hoje.getFullYear();
        var mes = String(hoje.getMonth() + 1).padStart(2, '0');
        var dia = String(hoje.getDate()).padStart(2, '0');
        return ano + '-' + mes + '-' + dia;
    }

    // Função para atualizar data máxima em todos os campos de data
    function atualizarDataMaxima() {
        var dataMaxima = obterDataMaxima();
        // Atualizar todos os campos de data de despesa
        container.querySelectorAll('input[type="date"][name^="data_despesa_"]').forEach(function(input) {
            input.setAttribute('max', dataMaxima);
        });
    }

    // Atualizar data máxima ao carregar a página
    setTimeout(function() {
        atualizarDataMaxima();
    }, 100);

    // Função para habilitar/desabilitar campos de despesa
    function toggleCamposDespesa(habilitar) {
        var linhas = container.querySelectorAll('.linha-despesa');
        linhas.forEach(function(linha) {
            var campos = linha.querySelectorAll('input, select');
            campos.forEach(function(campo) {
                campo.disabled = !habilitar;
            });
        });
        if (btnAdd) btnAdd.disabled = !habilitar;
    }

    // Inicialmente desabilitar campos
    toggleCamposDespesa(false);

    // Validação básica do e-mail do aprovador.
    function emailAprovadorValido(valor) {
        var re = /^[^\s@]+@[^\s@]+\.[^\s@]+$/i;
        return re.test((valor || '').trim());
    }

    function atualizarValidadeAprovador() {
        if (!aprovadorInput) return;
        var valor = (aprovadorInput.value || '').trim();
        if (valor && !emailAprovadorValido(valor)) {
            aprovadorInput.setCustomValidity('Informe um e-mail válido.');
        } else if (valor && emailUsuarioLogado && valor.toLowerCase() === emailUsuarioLogado.toLowerCase()) {
            aprovadorInput.setCustomValidity('Você não pode usar seu próprio e-mail como aprovador.');
        } else {
            aprovadorInput.setCustomValidity('');
        }
    }

    function podeEditarDespesa() {
        if (TELA.podeDeixarIncompleto) return true;
        var ccOk = !!(centroCusto && centroCusto.value);
        var aprovadorValor = (aprovadorInput && aprovadorInput.value) ? aprovadorInput.value.trim() : '';
        var naoEhProprioEmail = !(
            aprovadorValor &&
            emailUsuarioLogado &&
            aprovadorValor.toLowerCase() === emailUsuarioLogado.toLowerCase()
        );
        var aprovadorOk = !!(aprovadorInput && emailAprovadorValido(aprovadorValor) && naoEhProprioEmail);
        return ccOk && aprovadorOk;
    }

    function atualizarHabilitacaoDespesa() {
        atualizarValidadeAprovador();
        toggleCamposDespesa(podeEditarDespesa());
    }

    // Função para atualizar códigos de despesa baseado no centro de custo selecionado
    function atualizarCodigosDespesa(programaSelecionado) {
        var codigosFiltrados = [];

        // Debug: verificar se o programa existe
        console.log('Programa selecionado:', programaSelecionado);
        console.log('Códigos por programa disponíveis:', Object.keys(codigosPorPrograma));

        if (programaSelecionado && codigosPorPrograma && codigosPorPrograma[programaSelecionado]) {
            codigosFiltrados = codigosPorPrograma[programaSelecionado];
            console.log('Códigos filtrados encontrados:', codigosFiltrados.length);
        } else {
            // Se não houver programa selecionado, mostrar todos
            codigosFiltrados = codigosDespesa;
            console.log('Mostrando todos os códigos:', codigosFiltrados.length);
        }

        // Atualizar todos os selects de código no orçamento em todas as linhas
        container.querySelectorAll('select[name^="cod_despesa_"]').forEach(function(select) {
            var valorAtual = select.value;
            select.innerHTML = '<option value="">Selecione...</option>';

            codigosFiltrados.forEach(function(cod) {
                var option = document.createElement('option');
                option.value = cod.codigo;
                option.textContent = cod.codigo + ' - ' + cod.descricao;
                select.appendChild(option);
            });
            var optionOutro = document.createElement('option');
            optionOutro.value = 'Outro';
            optionOutro.textContent = 'Outro';
            select.appendChild(optionOutro);

            // Restaurar valor anterior se ainda existir
            if (valorAtual) {
                var optionExiste = Array.from(select.options).some(function(opt) {
                    return opt.value === valorAtual;
                });
                if (optionExiste) {
                    select.value = valorAtual;
                }
            }
        });
    }

    // Listener para Centro de Custo
    if (centroCusto) {
        centroCusto.addEventListener('change', function() {
            atualizarHabilitacaoDespesa();
            atualizarCodigosDespesa(this.value || null);
        });
    }

    // Listener para E-mail do Aprovador
    if (aprovadorInput) {
        aprovadorInput.addEventListener('input', function() {
            // Forçar mensagem nativa do browser se o domínio for inválido
            atualizarValidadeAprovador();
            atualizarHabilitacaoDespesa();
        });
        aprovadorInput.addEventListener('blur', function() {
            atualizarHabilitacaoDespesa();
        });
    }

    // Estado inicial (preenchidos via servidor/edição)
    atualizarHabilitacaoDespesa();

    // Evita comportamento estranho ao clicar na seção de itens quando dados gerais estão inválidos.
    if (container) {
        container.addEventListener('mousedown', function(e) {
            if (podeEditarDespesa()) return;
            e.preventDefault();
            if (centroCusto && !centroCusto.value) {
                centroCusto.focus();
                return;
            }
            if (aprovadorInput) {
                aprovadorInput.focus();
                aprovadorInput.reportValidity();
            }
        });
    }

    var modal = document.getElementById('modal-deslocamento');
    var inputKm = document.getElementById('modal-km');
    var btnModalConfirmar = document.getElementById('modal-confirmar');
    var btnModalCancelar = document.getElementById('modal-cancelar');
    var valorInputRef = null;
    var tipoDespesaRef = null;
    var kmInputRef = null;

    function abrirModalDeslocamento(linha) {
        valorInputRef = linha.querySelector('input[name^="valor_"]');
        tipoDespesaRef = linha.querySelector('select[name^="tipo_despesa_"]');
        kmInputRef = linha.querySelector('input[name^="km_"]');
        inputKm.value = (kmInputRef && kmInputRef.value) ? kmInputRef.value : '';
        inputKm.focus();
        modal.classList.add('aberto');
        modal.setAttribute('aria-hidden', 'false');
    }

    function fecharModalDeslocamento(manterTipoSelecionado) {
        if (!manterTipoSelecionado && tipoDespesaRef) {
            tipoDespesaRef.value = '';
            if (kmInputRef) kmInputRef.value = '';
            if (valorInputRef) valorInputRef.readOnly = false;
        }
        modal.classList.remove('aberto');
        modal.setAttribute('aria-hidden', 'true');
        valorInputRef = null;
        tipoDespesaRef = null;
        kmInputRef = null;
    }

    btnModalConfirmar.addEventListener('click', function() {
        var km = parseFloat(inputKm.value.replace(',', '.'), 10);
        if (isNaN(km) || km < 0) {
            inputKm.focus();
            return;
        }
        var valor = Math.round(km * 1.10 * 100) / 100;
        if (kmInputRef) {
            kmInputRef.value = km;
        }
        if (valorInputRef) {
            valorInputRef.value = valor.toLocaleString('pt-BR', {
                minimumFractionDigits: 2,
                maximumFractionDigits: 2
            });
            valorInputRef.readOnly = true;
        }
        fecharModalDeslocamento(true);
        if (typeof atualizarTotal === 'function') atualizarTotal();
    });

    btnModalCancelar.addEventListener('click', function() {
        fecharModalDeslocamento(false);
    });
    modal.addEventListener('click', function(e) {
        if (e.target === modal) fecharModalDeslocamento(false);
    });

    // Função para gerenciar exibição do anexo
    function setupAnexo(inputAnexo) {
        var anexoWrapper = inputAnexo.closest('.anexo-wrapper');
        var anexoInfo = anexoWrapper ? anexoWrapper.querySelector('.anexo-info') : null;
        var nomeArquivo = anexoInfo ? anexoInfo.querySelector('.nome-arquivo') : null;
        var btnRemover = anexoInfo ? anexoInfo.querySelector('.btn-remover-arquivo') : null;
        var customLabel = anexoWrapper ? anexoWrapper.querySelector('.custom-file-label') : null;

        function atualizarExibicaoAnexo() {
            if (inputAnexo.files && inputAnexo.files.length > 0) {
                var nome = inputAnexo.files[0].name;
                if (nomeArquivo) nomeArquivo.textContent = nome; // mantido para compatibilidade
                if (anexoInfo) anexoInfo.classList.add('hidden'); // usar label no lugar da caixa separada
                if (customLabel) {
                    // limpar conteúdo e montar texto + botão remover inline
                    customLabel.textContent = '';
                    var spanTexto = document.createElement('span');
                    spanTexto.className = 'custom-file-text';
                    spanTexto.textContent = nome;
                    var btnInline = document.createElement('button');
                    btnInline.type = 'button';
                    btnInline.className = 'btn-remover-inline';
                    btnInline.textContent = 'Remover';
                    btnInline.addEventListener('click', function(e) {
                        e.preventDefault();
                        e.stopPropagation();
                        inputAnexo.value = '';
                        if (customLabel) {
                            customLabel.textContent = 'Clique para selecionar um arquivo';
                            customLabel.classList.remove('has-file');
                        }
                    });
                    customLabel.appendChild(spanTexto);
                    customLabel.appendChild(btnInline);
                    customLabel.classList.add('has-file');
                }
            } else {
                if (anexoInfo) anexoInfo.classList.add('hidden'); // manter escondido
                if (customLabel) {
                    customLabel.textContent = 'Clique para selecionar um arquivo';
                    customLabel.classList.remove('has-file');
                }
            }
        }

        inputAnexo.addEventListener('change', atualizarExibicaoAnexo);

        if (btnRemover) {
            btnRemover.addEventListener('click', function() {
                inputAnexo.value = '';
                if (anexoInfo) anexoInfo.classList.add('hidden');
                if (customLabel) {
                    customLabel.textContent = 'Clique para selecionar um arquivo';
                    customLabel.classList.remove('has-file');
                }
            });
        }

        atualizarExibicaoAnexo();
    }

    container.addEventListener('change', function(e) {
        var sel = e.target;
        if (sel.name && sel.name.indexOf('tipo_despesa_') === 0) {
            var linha = sel.closest('.linha-despesa');
            if (linha) {
                var inputValorLinha = linha.querySelector('input[name^="valor_"]');
                if (inputValorLinha && !tipoExigeKm(sel.value)) {
                    inputValorLinha.readOnly = false;
                }
                if (tipoExigeKm(sel.value)) {
                    abrirModalDeslocamento(linha);
                }
                aplicarAnexoOpcional(linha, sel.value);
            }
        }
        // Mostrar campo "Outro" para código no orçamento por linha
        if (sel.tagName === 'SELECT' && sel.name && /^cod_despesa_\d+$/.test(sel.name)) {
            var linha = sel.closest('.linha-despesa');
            if (linha) {
                var idx = linha.getAttribute('data-index') || '0';
                var inputOutro = linha.querySelector('input[name="cod_despesa_outro_' + idx + '"]');
                if (inputOutro) {
                    if (sel.value === 'Outro') {
                        inputOutro.style.display = 'block';
                        inputOutro.focus();
                    } else {
                        inputOutro.style.display = 'none';
                    }
                }
            }
        }
    });

    // Garante que o campo manual continue editável enquanto "Outro" estiver selecionado.
    container.addEventListener('focusin', function(e) {
        var el = e.target;
        if (!el.name || el.name.indexOf('cod_despesa_outro_') !== 0) return;
        var idx = el.name.replace('cod_despesa_outro_', '');
        var linha = el.closest('.linha-despesa');
        if (!linha) return;
        var select = linha.querySelector('select[name="cod_despesa_' + idx + '"]');
        if (select && select.value === 'Outro') {
            el.style.display = 'block';
            el.removeAttribute('readonly');
            el.removeAttribute('disabled');
        }
    });

    // Mostra no próprio select o texto digitado em "Outro", sem perder a edição.
    container.addEventListener('input', function(e) {
        var el = e.target;
        if (!el.name || el.name.indexOf('cod_despesa_outro_') !== 0) return;
        var idx = el.name.replace('cod_despesa_outro_', '');
        var linha = el.closest('.linha-despesa');
        if (!linha) return;
        var select = linha.querySelector('select[name="cod_despesa_' + idx + '"]');
        if (!select || select.value !== 'Outro') return;
        var optionOutro = select.querySelector('option[value="Outro"]');
        if (!optionOutro) return;
        var valor = (el.value || '').trim();
        optionOutro.textContent = valor ? valor : 'Outro';
    });

    function novaLinha() {
        var div = document.createElement('div');
        div.className = 'linha-despesa';
        div.setAttribute('data-index', count);
        var optsTipo = tiposDespesa.map(function(t) { return '<option value="' + escapeHtml(t[0]) + '">' + escapeHtml(t[1]) + '</option>'; }).join('');

        // Usar códigos filtrados baseado no centro de custo selecionado
        var programaSelecionado = centroCusto ? centroCusto.value : null;
        var codigosParaUsar = [];
        if (programaSelecionado && codigosPorPrograma[programaSelecionado]) {
            codigosParaUsar = codigosPorPrograma[programaSelecionado];
        } else {
            codigosParaUsar = codigosDespesa;
        }
        var optsCod = codigosParaUsar.map(function(c) { return '<option value="' + escapeHtml(c.codigo) + '">' + escapeHtml(c.codigo) + ' - ' + escapeHtml(c.descricao) + '</option>'; }).join('');
        var dataMaxima = obterDataMaxima();
        div.innerHTML =
            '<div class="form-group"><label>Data da Despesa <span style="color: #e74c3c;">*</span></label><input type="date" name="data_despesa_' + count + '" required class="form-control" max="' + dataMaxima + '"></div>' +
            '<div class="form-group"><label>Tipo de Despesa <span style="color: #e74c3c;">*</span></label><select name="tipo_despesa_' + count + '" required class="form-control"><option value="">Selecione...</option>' + optsTipo + '</select></div>' +
            '<div class="form-group"><label>Código no Orçamento <span style="color: #e74c3c;">*</span></label><select name="cod_despesa_' + count + '" required class="form-control"><option value="">Selecione...</option>' + optsCod + '<option value="Outro">Outro</option></select><input type="text" name="cod_despesa_outro_' + count + '" class="form-control" placeholder="Digite o código no orçamento" maxlength="50" style="margin-top: 8px; display: none;"></div>' +
            '<div class="form-group-desc-valor-linha"><div class="desc-valor-campos"><div class="campo-desc-inner"><label>Descrição <span style="color: #e74c3c;">*</span></label><input type="text" name="descricao_' + count + '" placeholder="Descrição do item" required class="form-control desc-input" maxlength="300"></div><div class="campo-valor-inner"><label>Valor Solicitado (R$) <span style="color: #e74c3c;">*</span></label><input type="text" name="valor_' + count + '" step="0.01" min="0" placeholder="0,00" required class="form-control"><input type="hidden" name="km_' + count + '" value=""></div><div class="campo-anexo-inner"><label>Anexo <span class="anexo-required" style="color: #e74c3c;">*</span></label><div class="anexo-wrapper"><input type="file" name="anexo_' + count + '" accept=".pdf,.jpg,.jpeg,.png,.gif,.bmp,.webp,.svg,image/*" required class="input-anexo form-control" id="anexo-input-' + count + '"><label for="anexo-input-' + count + '" class="custom-file-label" id="anexo-label-' + count + '">Clique para selecionar um arquivo</label><div class="anexo-info hidden" id="anexo-info-' + count + '"><span class="nome-arquivo"></span><button type="button" class="btn-remover-arquivo">Remover</button></div></div></div></div><div class="char-counter char-counter-desc"><span class="char-count">0</span>/300 caracteres</div></div>' +
            '<div class="acoes-linha-container"><div></div><button type="button" class="btn-remover" title="Remover este item">Remover Item</button></div>';
        // Adicionar listener para tornar anexo opcional quando for Passagens de Ônibus
        var selectTipo = div.querySelector('select[name^="tipo_despesa_"]');
        var inputAnexo = div.querySelector('input[name^="anexo_"]');
        var asteriscoAnexo = div.querySelector('.anexo-required');
        if (selectTipo && inputAnexo) {
            selectTipo.addEventListener('change', function() {
                aplicarAnexoOpcional(div, this.value);
            });
            setupAnexo(inputAnexo);
        }
        // Aplicar máscara no campo de valor da nova linha
        var inputValor = div.querySelector('input[name^="valor_"]');
        if (inputValor) {
            aplicarMascaraValor(inputValor);
        }
        // Configurar contador de caracteres na descrição
        var inputDesc = div.querySelector('input[name^="descricao_"]');
        if (inputDesc) {
            setupDescricaoCounter(inputDesc);
        }
        div.querySelector('.btn-remover').addEventListener('click', function() {
            if (container.querySelectorAll('.linha-despesa').length > 1) {
                div.remove();
                atualizarContadorItens();
            }
            setTimeout(function() { if (typeof atualizarTotal === 'function') atualizarTotal(); }, 0);
        });
        container.appendChild(div);
        // Atualizar data máxima após adicionar nova linha
        atualizarDataMaxima();
        count++;
    }

    btnAdd.addEventListener('click', function() {
        novaLinha();
        atualizarContadorItens();
    });

    // Função para atualizar contador de itens e visibilidade do botão remover
    function atualizarContadorItens() {
        var contador = document.getElementById('contador-itens');
        var numItens = container.querySelectorAll('.linha-despesa').length;
        if (contador) {
            contador.textContent = numItens + (numItens === 1 ? ' item' : ' itens');
        }

        // Mostrar/ocultar botões de remover baseado no número de itens
        var botoesRemover = container.querySelectorAll('.acoes-linha-container');
        botoesRemover.forEach(function(acoesContainer) {
            if (numItens > 1) {
                acoesContainer.style.display = 'flex';
            } else {
                acoesContainer.style.display = 'none';
            }
        });
    }

    // Adicionar listener para anexo opcional quando for Passagens de Ônibus na linha inicial
    var linhaInicial = container.querySelector('.linha-despesa');
    if (linhaInicial) {
        var selectTipoInicial = linhaInicial.querySelector('select[name^="tipo_despesa_"]');
        var inputAnexoInicial = linhaInicial.querySelector('input[name^="anexo_"]');
        var asteriscoAnexoInicial = linhaInicial.querySelector('.anexo-required');
        if (selectTipoInicial && inputAnexoInicial) {
            selectTipoInicial.addEventListener('change', function() {
                aplicarAnexoOpcional(linhaInicial, this.value);
            });
            setupAnexo(inputAnexoInicial);
        }
    }

    // Função para configurar contador de caracteres em campo de descrição
    function setupDescricaoCounter(input) {
        if (!input) return;
        var wrapper = input.closest('.form-group-desc-valor-linha') || input.closest('.form-group');
        if (!wrapper) return;
        var counter = wrapper.querySelector('.char-count');
        if (!counter) return;

        function updateCounter() {
            var len = input.value.length;
            counter.textContent = len;
            var counterDiv = wrapper.querySelector('.char-counter-desc') || wrapper.querySelector('.char-counter');
            if (len >= 300) {
                counterDiv.style.color = '#e74c3c';
                counterDiv.style.fontWeight = 'bold';
                if (len === 300 && !input.dataset.warned) {
                    input.dataset.warned = 'true';
                    alert('Atenção: Você atingiu o limite de 300 caracteres para a descrição.');
                }
            } else if (len >= 280) {
                counterDiv.style.color = '#f39c12';
            } else {
                counterDiv.style.color = '#7f8c8d';
                counterDiv.style.fontWeight = 'normal';
                delete input.dataset.warned;
            }
        }

        input.addEventListener('input', updateCounter);
        input.addEventListener('keyup', updateCounter);
        updateCounter();
    }

    // Configurar contador no campo inicial
    var descInicial = container.querySelector('input[name="descricao_0"]');
    if (descInicial) {
        setupDescricaoCounter(descInicial);
    }

    document.querySelectorAll('.btn-remover').forEach(function(btn) {
        btn.addEventListener('click', function() {
            var linhas = container.querySelectorAll('.linha-despesa');
            if (linhas.length > 1) {
                btn.closest('.linha-despesa').remove();
                atualizarContadorItens();
            }
            setTimeout(function() { if (typeof atualizarTotal === 'function') atualizarTotal(); }, 0);
        });
    });

    // Inicializar contador
    atualizarContadorItens();

    // Função para aplicar máscara de valor monetário
    function aplicarMascaraValor(input) {
        input.addEventListener('input', function(e) {
            var valor = e.target.value;
            // Remove tudo que não é número
            valor = valor.replace(/\D/g, '');

            if (valor === '') {
                e.target.value = '';
                atualizarTotal();
                return;
            }

            // Converte para número e divide por 100 para ter centavos
            var valorNumerico = parseInt(valor, 10) / 100;

            // Formata com ponto para milhares e vírgula para decimais
            var valorFormatado = valorNumerico.toLocaleString('pt-BR', {
                minimumFractionDigits: 2,
                maximumFractionDigits: 2
            });

            e.target.value = valorFormatado;
            atualizarTotal();
        });

        // Permitir backspace e delete
        input.addEventListener('keydown', function(e) {
            if (e.key === 'Backspace' || e.key === 'Delete') {
                setTimeout(function() {
                    atualizarTotal();
                }, 10);
            }
        });
    }

    // Aplicar máscara em todos os campos de valor existentes
    container.querySelectorAll('input[name^="valor_"]').forEach(function(input) {
        aplicarMascaraValor(input);
    });

    function atualizarTotal() {
        var total = 0;
        container.querySelectorAll('input[name^="valor_"]').forEach(function(input) {
            var valorTexto = (input.value || '').trim();
            var valorLimpo = '';
            if (valorTexto.indexOf(',') !== -1) {
                // Formato pt-BR: 1.234,56
                valorLimpo = valorTexto.replace(/\./g, '').replace(',', '.');
            } else {
                // Formato com ponto decimal: 1234.56
                valorLimpo = valorTexto;
            }
            var v = parseFloat(valorLimpo) || 0;
            total += v;
        });
        var el = document.getElementById('valor-total');
        if (el) el.textContent = 'R$ ' + total.toLocaleString('pt-BR', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        });
    }

    var form = document.getElementById('form-reembolso');
    form.addEventListener('input', function(e) {
        if (e.target.name && e.target.name.indexOf('valor_') === 0) {
            // A máscara já atualiza o total, não precisa chamar novamente
        }
    });
    form.addEventListener('change', function(e) {
        if (e.target.name && e.target.name.indexOf('valor_') === 0) {
            atualizarTotal();
        }
    });
    atualizarTotal();

    // Controle de forma de pagamento
    var formaPagamento = document.getElementById('forma_pagamento');
    var camposPix = document.getElementById('campos-pix');
    var camposTransferencia = document.getElementById('campos-transferencia');

    // Função para atualizar campos quando Carteira Digital é selecionado
    function atualizarCamposCarteiraDigital(isCarteiraDigital) {
        var agenciaGroup = document.getElementById('transf-agencia-group');
        var contaTipoGroup = document.getElementById('transf-conta-tipo-group');
        var contaNumeroGroup = document.getElementById('transf-conta-numero-group');
        var carteiraDigitalGroup = document.getElementById('transf-carteira-digital-group');
        var transfAgencia = document.getElementById('transf_agencia');
        var transfContaTipo = document.getElementById('transf_conta_tipo');
        var transfContaNumero = document.getElementById('transf_conta_numero');
        var transfCarteiraDigital = document.getElementById('transf_carteira_digital');

        if (isCarteiraDigital) {
            if (agenciaGroup) agenciaGroup.style.display = 'none';
            if (contaTipoGroup) contaTipoGroup.style.display = 'none';
            if (contaNumeroGroup) contaNumeroGroup.style.display = 'none';
            if (carteiraDigitalGroup) carteiraDigitalGroup.style.display = 'block';
            if (transfAgencia) transfAgencia.removeAttribute('required');
            if (transfContaTipo) transfContaTipo.removeAttribute('required');
            if (transfContaNumero) transfContaNumero.removeAttribute('required');
            if (transfCarteiraDigital) transfCarteiraDigital.setAttribute('required', 'required');
        } else {
            if (agenciaGroup) agenciaGroup.style.display = 'block';
            if (contaTipoGroup) contaTipoGroup.style.display = 'block';
            if (contaNumeroGroup) contaNumeroGroup.style.display = 'block';
            if (carteiraDigitalGroup) carteiraDigitalGroup.style.display = 'none';
            if (transfAgencia) transfAgencia.setAttribute('required', 'required');
            if (transfContaTipo) transfContaTipo.setAttribute('required', 'required');
            if (transfContaNumero) transfContaNumero.setAttribute('required', 'required');
            if (transfCarteiraDigital) transfCarteiraDigital.removeAttribute('required');
        }
    }

    function atualizarCamposPagamento() {
        var forma = formaPagamento ? formaPagamento.value : '';

        if (forma === 'PIX') {
            if (camposPix) camposPix.style.display = 'block';
            if (camposTransferencia) camposTransferencia.style.display = 'none';
            // Tornar campos PIX obrigatórios
            var pixChave = document.getElementById('pix_chave');
            var pixBanco = document.getElementById('pix_banco');
            var pixCpf = document.getElementById('pix_cpf');
            if (pixChave) pixChave.setAttribute('required', 'required');
            if (pixBanco) pixBanco.setAttribute('required', 'required');
            if (pixCpf) pixCpf.setAttribute('required', 'required');
            // Remover obrigatoriedade dos campos de transferência
            var transfBanco = document.getElementById('transf_banco');
            var transfAgencia = document.getElementById('transf_agencia');
            var transfContaTipo = document.getElementById('transf_conta_tipo');
            var transfContaNumero = document.getElementById('transf_conta_numero');
            var transfCpf = document.getElementById('transf_cpf');
            var transfCarteiraDigital = document.getElementById('transf_carteira_digital');
            if (transfBanco) transfBanco.removeAttribute('required');
            if (transfAgencia) transfAgencia.removeAttribute('required');
            if (transfContaTipo) transfContaTipo.removeAttribute('required');
            if (transfContaNumero) transfContaNumero.removeAttribute('required');
            if (transfCpf) transfCpf.removeAttribute('required');
            if (transfCarteiraDigital) transfCarteiraDigital.removeAttribute('required');
        } else if (forma === 'TRANSFERENCIA') {
            if (camposPix) camposPix.style.display = 'none';
            if (camposTransferencia) camposTransferencia.style.display = 'block';
            // Remover obrigatoriedade dos campos PIX
            var pixChave = document.getElementById('pix_chave');
            var pixBanco = document.getElementById('pix_banco');
            var pixCpf = document.getElementById('pix_cpf');
            if (pixChave) pixChave.removeAttribute('required');
            if (pixBanco) pixBanco.removeAttribute('required');
            if (pixCpf) pixCpf.removeAttribute('required');
            // Verificar se é Carteira Digital
            var transfBanco = document.getElementById('transf_banco');
            var isCarteiraDigital = transfBanco && transfBanco.value === 'Carteira Digital';
            atualizarCamposCarteiraDigital(isCarteiraDigital);
            // Tornar campos de transferência obrigatórios
            var transfCpf = document.getElementById('transf_cpf');
            if (transfBanco) transfBanco.setAttribute('required', 'required');
            if (transfCpf) transfCpf.setAttribute('required', 'required');
        } else {
            if (camposPix) camposPix.style.display = 'none';
            if (camposTransferencia) camposTransferencia.style.display = 'none';
            // Remover obrigatoriedade de todos os campos
            var pixChave = document.getElementById('pix_chave');
            var pixBanco = document.getElementById('pix_banco');
            var pixCpf = document.getElementById('pix_cpf');
            var transfBanco = document.getElementById('transf_banco');
            var transfAgencia = document.getElementById('transf_agencia');
            var transfContaTipo = document.getElementById('transf_conta_tipo');
            var transfContaNumero = document.getElementById('transf_conta_numero');
            var transfCarteiraDigital = document.getElementById('transf_carteira_digital');
            if (pixChave) pixChave.removeAttribute('required');
            if (pixBanco) pixBanco.removeAttribute('required');
            if (pixCpf) pixCpf.removeAttribute('required');
            if (transfBanco) transfBanco.removeAttribute('required');
            if (transfAgencia) transfAgencia.removeAttribute('required');
            if (transfContaTipo) transfContaTipo.removeAttribute('required');
            if (transfContaNumero) transfContaNumero.removeAttribute('required');
            if (transfCarteiraDigital) transfCarteiraDigital.removeAttribute('required');
        }
    }

    // Função para atualizar campo "Outro" para banco PIX
    function atualizarCampoOutroPix() {
        var pixBanco = document.getElementById('pix_banco');
        var pixBancoOutroGroup = document.getElementById('pix-banco-outro-group');
        var pixBancoOutro = document.getElementById('pix_banco_outro');
        var isOutro = pixBanco && pixBanco.value === 'Outro';

        if (pixBancoOutroGroup) {
            pixBancoOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (pixBancoOutro) {
            if (isOutro) {
                pixBancoOutro.setAttribute('required', 'required');
            } else {
                pixBancoOutro.removeAttribute('required');
                if (!isOutro) {
                    pixBancoOutro.value = '';
                }
            }
        }
    }

    // Função para atualizar campo "Outro" para banco Transferência
    function atualizarCampoOutroTransf() {
        var transfBanco = document.getElementById('transf_banco');
        var transfBancoOutroGroup = document.getElementById('transf-banco-outro-group');
        var transfBancoOutro = document.getElementById('transf_banco_outro');
        var isOutro = transfBanco && transfBanco.value === 'Outro';

        if (transfBancoOutroGroup) {
            transfBancoOutroGroup.style.display = isOutro ? 'block' : 'none';
        }

        if (transfBancoOutro) {
            if (isOutro) {
                transfBancoOutro.setAttribute('required', 'required');
            } else {
                transfBancoOutro.removeAttribute('required');
                if (!isOutro) {
                    transfBancoOutro.value = '';
                }
            }
        }
    }

    // Listener para mudança no banco PIX
    var pixBanco = document.getElementById('pix_banco');
    if (pixBanco) {
        pixBanco.addEventListener('change', function() {
            atualizarCampoOutroPix();
        });
        // Verificar estado inicial
        atualizarCampoOutroPix();
    }

    // Listener para mudança no banco de transferência
    var transfBanco = document.getElementById('transf_banco');
    if (transfBanco) {
        transfBanco.addEventListener('change', function() {
            atualizarCampoOutroTransf();
            atualizarCamposCarteiraDigital(this.value === 'Carteira Digital');
        });
        // Verificar estado inicial
        atualizarCampoOutroTransf();
    }

    // Garantir que os campos estejam ocultos inicialmente
    if (camposPix) camposPix.style.display = 'none';
    if (camposTransferencia) camposTransferencia.style.display = 'none';
    validarCpfCnpjEmTempoReal();

    if (formaPagamento) {
        formaPagamento.addEventListener('change', atualizarCamposPagamento);
        formaPagamento.addEventListener('change', validarCpfCnpjEmTempoReal);
    }

    // Botão para usar dados do perfil
    var btnUsarDadosPerfil = document.getElementById('btn-usar-dados-perfil');
    if (btnUsarDadosPerfil) {
        btnUsarDadosPerfil.addEventListener('click', function() {
            // Dados do perfil passados via template
            var perfilData = TELA.perfil;

            // Preencher forma de pagamento
            if (perfilData.forma_pagamento && formaPagamento) {
                formaPagamento.value = perfilData.forma_pagamento;
                atualizarCamposPagamento();
            }

            // Preencher campos PIX
            if (perfilData.forma_pagamento === 'PIX') {
                var pixChave = document.getElementById('pix_chave');
                var pixBanco = document.getElementById('pix_banco');
                var pixBancoOutro = document.getElementById('pix_banco_outro');
                var pixCpf = document.getElementById('pix_cpf');
                if (pixChave && perfilData.chave_pix) pixChave.value = perfilData.chave_pix;
                if (pixBanco && perfilData.banco_pix) {
                    // Verificar se o banco está na lista de choices
                    var bancoNaLista = false;
                    var selectOptions = pixBanco.querySelectorAll('option');
                    for (var i = 0; i < selectOptions.length; i++) {
                        if (selectOptions[i].value === perfilData.banco_pix) {
                            bancoNaLista = true;
                            break;
                        }
                    }

                    if (bancoNaLista) {
                        pixBanco.value = perfilData.banco_pix;
                    } else {
                        // Se não estiver na lista, usar "Outro" e preencher campo
                        pixBanco.value = 'Outro';
                        if (pixBancoOutro) {
                            pixBancoOutro.value = perfilData.banco_pix;
                        }
                        atualizarCampoOutroPix();
                    }
                }
                if (pixCpf && perfilData.cpf_pix) pixCpf.value = perfilData.cpf_pix;
            }

            // Preencher campos Transferência
            if (perfilData.forma_pagamento === 'TRANSFERENCIA') {
                var transfBanco = document.getElementById('transf_banco');
                var transfBancoOutro = document.getElementById('transf_banco_outro');
                var transfAgencia = document.getElementById('transf_agencia');
                var transfContaTipo = document.getElementById('transf_conta_tipo');
                var transfContaNumero = document.getElementById('transf_conta_numero');
                var transfCpf = document.getElementById('transf_cpf');

                if (transfBanco && perfilData.banco_transf) {
                    // Verificar se o banco está na lista de choices
                    var bancoNaLista = false;
                    var selectOptions = transfBanco.querySelectorAll('option');
                    for (var i = 0; i < selectOptions.length; i++) {
                        if (selectOptions[i].value === perfilData.banco_transf) {
                            bancoNaLista = true;
                            break;
                        }
                    }

                    if (bancoNaLista) {
                        transfBanco.value = perfilData.banco_transf;
                    } else {
                        // Se não estiver na lista, usar "Outro" e preencher campo
                        transfBanco.value = 'Outro';
                        if (transfBancoOutro) {
                            transfBancoOutro.value = perfilData.banco_transf;
                        }
                        atualizarCampoOutroTransf();
                    }

                    // Verificar se é Carteira Digital
                    if (perfilData.banco_transf === 'Carteira Digital') {
                        atualizarCamposCarteiraDigital(true);
                    }
                }

                if (transfAgencia && perfilData.agencia) transfAgencia.value = perfilData.agencia;
                if (transfContaTipo && perfilData.conta_tipo) transfContaTipo.value = perfilData.conta_tipo;
                if (transfContaNumero && perfilData.conta_numero) transfContaNumero.value = perfilData.conta_numero;
                if (transfCpf && perfilData.cpf_transferencia) transfCpf.value = perfilData.cpf_transferencia;
            }

            // Feedback visual
            btnUsarDadosPerfil.textContent = '✓ Dados preenchidos!';
            setTimeout(function() {
                btnUsarDadosPerfil.textContent = '📋 Usar dados do perfil';
            }, 2000);
        });
    }

    // Função para aplicar máscara de CPF ou CNPJ
    function aplicarMascaraCPFCNPJ(value) {
        var numeros = value.replace(/\D/g, '');

        // Se tiver 11 dígitos ou menos, aplicar máscara de CPF
        if (numeros.length <= 11) {
            if (numeros.length <= 3) {
                return numeros;
            } else if (numeros.length <= 6) {
                return numeros.substring(0, 3) + '.' + numeros.substring(3);
            } else if (numeros.length <= 9) {
                return numeros.substring(0, 3) + '.' + numeros.substring(3, 6) + '.' + numeros.substring(6);
            } else {
                return numeros.substring(0, 3) + '.' + numeros.substring(3, 6) + '.' + numeros.substring(6, 9) + '-' + numeros.substring(9, 11);
            }
        } else {
            // Se tiver mais de 11 dígitos, aplicar máscara de CNPJ
            if (numeros.length <= 14) {
                if (numeros.length <= 2) {
                    return numeros;
                } else if (numeros.length <= 5) {
                    return numeros.substring(0, 2) + '.' + numeros.substring(2);
                } else if (numeros.length <= 8) {
                    return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5);
                } else if (numeros.length <= 12) {
                    return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8);
                } else {
                    return numeros.substring(0, 2) + '.' + numeros.substring(2, 5) + '.' + numeros.substring(5, 8) + '/' + numeros.substring(8, 12) + '-' + numeros.substring(12, 14);
                }
            }
        }
        return value;
    }

    // Máscara para CPF/CNPJ no PIX
    var pixCpf = document.getElementById('pix_cpf');
    if (pixCpf) {
        pixCpf.addEventListener('input', function(e) {
            e.target.value = aplicarMascaraCPFCNPJ(e.target.value);
            validarCpfCnpjEmTempoReal();
        });
        pixCpf.addEventListener('blur', validarCpfCnpjEmTempoReal);
    }

    // Máscara para CPF/CNPJ na Transferência
    var transfCpf = document.getElementById('transf_cpf');
    if (transfCpf) {
        transfCpf.addEventListener('input', function(e) {
            e.target.value = aplicarMascaraCPFCNPJ(e.target.value);
            validarCpfCnpjEmTempoReal();
        });
        transfCpf.addEventListener('blur', validarCpfCnpjEmTempoReal);
    }

    // Máscaras para Agência e Conta
    (function() {
        var agenciaInput = document.getElementById('transf_agencia');
        var contaInput = document.getElementById('transf_conta_numero');

        function aplicarMascaraAgencia(value) {
            var numeros = value.replace(/\D/g, '');
            if (numeros.length > 5) {
                numeros = numeros.substring(0, 5);
            }
            return numeros;
        }

        function aplicarMascaraConta(value) {
            var numeros = value.replace(/\D/g, '');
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

    // Função para validar CPF/CNPJ
    function validarCPFCNPJ(valor) {
        var numeros = valor.replace(/\D/g, '');
        return numeros.length === 11 || numeros.length === 14;
    }

    function atualizarErroCpfCnpj(input, mensagem) {
        if (!input) return;
        var formGroup = input.closest('.form-group');
        if (!formGroup) return;

        var erroExistente = formGroup.querySelector('.cpf-cnpj-erro');
        if (mensagem) {
            if (!erroExistente) {
                erroExistente = document.createElement('div');
                erroExistente.className = 'cpf-cnpj-erro';
                input.insertAdjacentElement('afterend', erroExistente);
            }
            erroExistente.textContent = mensagem;
            input.classList.add('cpf-cnpj-invalido');
        } else {
            if (erroExistente) {
                erroExistente.remove();
            }
            input.classList.remove('cpf-cnpj-invalido');
        }
    }

    function validarCpfCnpjEmTempoReal() {
        var form = document.getElementById('form-reembolso');
        var submitBtn = form ? form.querySelector('button[type="submit"]') : null;
        var forma = formaPagamento ? formaPagamento.value : '';
        var invalido = false;

        var pixCpf = document.getElementById('pix_cpf');
        var transfCpf = document.getElementById('transf_cpf');

        if (forma === 'PIX') {
            if (pixCpf && pixCpf.value.trim() && !validarCPFCNPJ(pixCpf.value)) {
                atualizarErroCpfCnpj(pixCpf, 'CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                invalido = true;
            } else {
                atualizarErroCpfCnpj(pixCpf, '');
            }
            atualizarErroCpfCnpj(transfCpf, '');
        } else if (forma === 'TRANSFERENCIA') {
            if (transfCpf && transfCpf.value.trim() && !validarCPFCNPJ(transfCpf.value)) {
                atualizarErroCpfCnpj(transfCpf, 'CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                invalido = true;
            } else {
                atualizarErroCpfCnpj(transfCpf, '');
            }
            atualizarErroCpfCnpj(pixCpf, '');
        } else {
            atualizarErroCpfCnpj(pixCpf, '');
            atualizarErroCpfCnpj(transfCpf, '');
        }

        if (submitBtn) {
            submitBtn.disabled = invalido;
            submitBtn.style.opacity = invalido ? '0.65' : '1';
            submitBtn.style.cursor = invalido ? 'not-allowed' : 'pointer';
            submitBtn.title = invalido ? 'Corrija o CPF/CNPJ para enviar a solicitação.' : '';
        }

        return !invalido;
    }

    // Função para validar formulário antes de submeter
    function validarFormularioPagamento() {
        var forma = formaPagamento ? formaPagamento.value : '';

        if (!forma) {
            alert('Por favor, selecione uma forma de pagamento.');
            return false;
        }

        if (forma === 'PIX') {
            var pixChave = document.getElementById('pix_chave');
            var pixBanco = document.getElementById('pix_banco');
            var pixCpf = document.getElementById('pix_cpf');

            if (!pixChave || !pixChave.value.trim()) {
                alert('Por favor, preencha a Chave PIX.');
                if (pixChave) pixChave.focus();
                return false;
            }

            if (!pixBanco || !pixBanco.value || pixBanco.value === '' || pixBanco.value === 'Selecione...') {
                alert('Por favor, selecione o banco.');
                if (pixBanco) pixBanco.focus();
                return false;
            }

            if (pixBanco.value === 'Outro') {
                var pixBancoOutro = document.getElementById('pix_banco_outro');
                if (!pixBancoOutro || !pixBancoOutro.value.trim()) {
                    alert('Por favor, digite o nome do banco.');
                    if (pixBancoOutro) pixBancoOutro.focus();
                    return false;
                }
            }

            if (!pixCpf || !pixCpf.value.trim()) {
                alert('Por favor, preencha o CPF/CNPJ.');
                if (pixCpf) pixCpf.focus();
                return false;
            }

            if (!validarCPFCNPJ(pixCpf.value)) {
                alert('CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                if (pixCpf) pixCpf.focus();
                return false;
            }
        } else if (forma === 'TRANSFERENCIA') {
            var transfBanco = document.getElementById('transf_banco');
            var transfAgencia = document.getElementById('transf_agencia');
            var transfContaTipo = document.getElementById('transf_conta_tipo');
            var transfContaNumero = document.getElementById('transf_conta_numero');
            var transfCpf = document.getElementById('transf_cpf');
            var transfCarteiraDigital = document.getElementById('transf_carteira_digital');

            if (!transfBanco || !transfBanco.value || transfBanco.value === '' || transfBanco.value === 'Selecione...') {
                alert('Por favor, selecione o banco.');
                if (transfBanco) transfBanco.focus();
                return false;
            }

            if (transfBanco.value === 'Outro') {
                var transfBancoOutro = document.getElementById('transf_banco_outro');
                if (!transfBancoOutro || !transfBancoOutro.value.trim()) {
                    alert('Por favor, digite o nome do banco.');
                    if (transfBancoOutro) transfBancoOutro.focus();
                    return false;
                }
            }

            var isCarteiraDigital = transfBanco.value === 'Carteira Digital';

            if (isCarteiraDigital) {
                // Para Carteira Digital, validar apenas o campo de chave
                if (!transfCarteiraDigital || !transfCarteiraDigital.value.trim()) {
                    alert('Por favor, preencha a chave (E-mail, CPF ou Telefone).');
                    if (transfCarteiraDigital) transfCarteiraDigital.focus();
                    return false;
                }
            } else {
                // Para banco tradicional, validar agência, conta e CPF
                if (!transfAgencia || !transfAgencia.value.trim()) {
                    alert('Por favor, preencha a agência.');
                    if (transfAgencia) transfAgencia.focus();
                    return false;
                } else {
                    // Validar formato da agência: 4 a 5 dígitos (com ou sem hífen)
                    var agenciaNumeros = transfAgencia.value.replace(/\D/g, '');
                    if (agenciaNumeros.length < 4 || agenciaNumeros.length > 5) {
                        alert('Agência deve ter 4 a 5 dígitos.');
                        if (transfAgencia) transfAgencia.focus();
                        return false;
                    }
                }

                if (!transfContaTipo || !transfContaTipo.value.trim()) {
                    alert('Por favor, selecione o tipo de conta.');
                    if (transfContaTipo) transfContaTipo.focus();
                    return false;
                }

                if (!transfContaNumero || !transfContaNumero.value.trim()) {
                    alert('Por favor, preencha o número da conta.');
                    if (transfContaNumero) transfContaNumero.focus();
                    return false;
                } else {
                    // Validar formato da conta: 5 a 13 dígitos (com ou sem hífen)
                    var contaNumeros = transfContaNumero.value.replace(/\D/g, '');
                    if (contaNumeros.length < 5 || contaNumeros.length > 13) {
                        alert('Conta deve ter 5 a 13 dígitos.');
                        if (transfContaNumero) transfContaNumero.focus();
                        return false;
                    }
                }
            }

            if (!transfCpf || !transfCpf.value.trim()) {
                alert('Por favor, preencha o CPF/CNPJ.');
                if (transfCpf) transfCpf.focus();
                return false;
            }

            if (!validarCPFCNPJ(transfCpf.value)) {
                alert('CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.');
                if (transfCpf) transfCpf.focus();
                return false;
            }

        }

        return true;
    }

    // Pré-preencher dados se houver erro de validação (dados do POST)
    if (TELA.dadosPost) {
    setTimeout(function() {
        var dadosPost = TELA.dadosPost;

        // Preencher centro de custo
        if (dadosPost.centro_custo) {
            var centroCusto = document.getElementById('centro_custo');
            if (centroCusto) centroCusto.value = dadosPost.centro_custo;
        }

        // Preencher nome do gestor
        if (dadosPost.nome_gestor) {
            var nomeGestor = document.getElementById('nome_gestor');
            if (nomeGestor) nomeGestor.value = dadosPost.nome_gestor;
        }

        // Preencher forma de pagamento
        if (dadosPost.forma_pagamento && formaPagamento) {
            formaPagamento.value = dadosPost.forma_pagamento;
            atualizarCamposPagamento();

            // Preencher campos PIX
            if (dadosPost.forma_pagamento === 'PIX') {
                var pixChave = document.getElementById('pix_chave');
                var pixBanco = document.getElementById('pix_banco');
                var pixBancoOutro = document.getElementById('pix_banco_outro');
                var pixCpf = document.getElementById('pix_cpf');
                if (pixChave && dadosPost.pix_chave) pixChave.value = dadosPost.pix_chave;
                if (pixBanco && dadosPost.pix_banco) {
                    // Verificar se o banco está na lista de choices
                    var bancoNaLista = false;
                    var selectOptions = pixBanco.querySelectorAll('option');
                    for (var i = 0; i < selectOptions.length; i++) {
                        if (selectOptions[i].value === dadosPost.pix_banco) {
                            bancoNaLista = true;
                            break;
                        }
                    }

                    if (bancoNaLista) {
                        pixBanco.value = dadosPost.pix_banco;
                    } else {
                        // Se não estiver na lista, usar "Outro" e preencher campo
                        pixBanco.value = 'Outro';
                        if (pixBancoOutro) {
                            pixBancoOutro.value = dadosPost.pix_banco;
                        }
                        atualizarCampoOutroPix();
                    }
                }
                if (pixCpf && dadosPost.pix_cpf) pixCpf.value = dadosPost.pix_cpf;
            }

            // Preencher campos Transferência
            if (dadosPost.forma_pagamento === 'TRANSFERENCIA') {
                var transfBanco = document.getElementById('transf_banco');
                var transfBancoOutro = document.getElementById('transf_banco_outro');
                var transfAgencia = document.getElementById('transf_agencia');
                var transfContaTipo = document.getElementById('transf_conta_tipo');
                var transfContaNumero = document.getElementById('transf_conta_numero');
                var transfCpf = document.getElementById('transf_cpf');
                var transfCarteiraDigital = document.getElementById('transf_carteira_digital');

                if (transfBanco && dadosPost.transf_banco) {
                    // Verificar se o banco está na lista de choices
                    var bancoNaLista = false;
                    var selectOptions = transfBanco.querySelectorAll('option');
                    for (var i = 0; i < selectOptions.length; i++) {
                        if (selectOptions[i].value === dadosPost.transf_banco) {
                            bancoNaLista = true;
                            break;
                        }
                    }

                    if (bancoNaLista) {
                        transfBanco.value = dadosPost.transf_banco;
                    } else {
                        // Se não estiver na lista, usar "Outro" e preencher campo
                        transfBanco.value = 'Outro';
                        if (transfBancoOutro) {
                            transfBancoOutro.value = dadosPost.transf_banco;
                        }
                        atualizarCampoOutroTransf();
                    }

                    // Verificar se é Carteira Digital
                    if (dadosPost.transf_banco === 'Carteira Digital') {
                        atualizarCamposCarteiraDigital(true);
                        if (transfCarteiraDigital && dadosPost.transf_conta_numero) {
                            transfCarteiraDigital.value = dadosPost.transf_conta_numero;
                        }
                    } else {
                        atualizarCamposCarteiraDigital(false);
                        if (transfAgencia && dadosPost.transf_agencia) transfAgencia.value = dadosPost.transf_agencia;
                        if (transfContaTipo && dadosPost.transf_conta_tipo) transfContaTipo.value = dadosPost.transf_conta_tipo;
                        if (transfContaNumero && dadosPost.transf_conta_numero) transfContaNumero.value = dadosPost.transf_conta_numero;
                    }
                }

                if (transfCpf && dadosPost.transf_cpf) transfCpf.value = dadosPost.transf_cpf;
            }
        }

        // Preencher itens do POST (se houver)
        // Nota: Os itens precisam ser reconstruídos do POST, mas isso é mais complexo
        // Por enquanto, apenas os campos de pagamento são mantidos
    }, 100);
    }

    // Pré-preencher dados se estiver editando
    if (TELA.solicitacao) {
    setTimeout(function() {
        var sol = TELA.solicitacao;

        // Preencher nome do gestor primeiro para o botão "Adicionar Item" habilitar junto com o centro de custo
        if (sol.nome_gestor) {
            var nomeGestor = document.getElementById('nome_gestor');
            if (nomeGestor) nomeGestor.value = sol.nome_gestor;
        }

        // Preencher centro de custo
        if (sol.centro_custo) {
            var centroCustoEl = document.getElementById('centro_custo');
            if (centroCustoEl) {
                centroCustoEl.value = sol.centro_custo;
                // Disparar evento change para atualizar códigos de despesa
                if (centroCustoEl.dispatchEvent) {
                    centroCustoEl.dispatchEvent(new Event('change'));
                }
            }
        }

        atualizarHabilitacaoDespesa();

        // Preencher forma de pagamento
        if (sol.forma_pagamento && formaPagamento) {
            formaPagamento.value = sol.forma_pagamento;
            atualizarCamposPagamento();

            // Preencher campos PIX
            if (sol.forma_pagamento === 'PIX') {
                var pixChave = document.getElementById('pix_chave');
                var pixBanco = document.getElementById('pix_banco');
                var pixBancoOutro = document.getElementById('pix_banco_outro');
                var pixCpf = document.getElementById('pix_cpf');
                if (pixChave && sol.pix_chave) pixChave.value = sol.pix_chave;
                if (pixBanco && sol.pix_banco) {
                    // Verificar se o banco está na lista de choices
                    var bancoNaLista = false;
                    var selectOptions = pixBanco.querySelectorAll('option');
                    for (var i = 0; i < selectOptions.length; i++) {
                        if (selectOptions[i].value === sol.pix_banco) {
                            bancoNaLista = true;
                            break;
                        }
                    }

                    if (bancoNaLista) {
                        pixBanco.value = sol.pix_banco;
                    } else {
                        // Se não estiver na lista, usar "Outro" e preencher campo
                        pixBanco.value = 'Outro';
                        if (pixBancoOutro) {
                            pixBancoOutro.value = sol.pix_banco;
                        }
                        atualizarCampoOutroPix();
                    }
                }
                if (pixCpf && sol.pix_cpf) pixCpf.value = sol.pix_cpf;
            }

            // Preencher campos Transferência
            if (sol.forma_pagamento === 'TRANSFERENCIA') {
                var transfBanco = document.getElementById('transf_banco');
                var transfAgencia = document.getElementById('transf_agencia');
                var transfContaTipo = document.getElementById('transf_conta_tipo');
                var transfContaNumero = document.getElementById('transf_conta_numero');
                var transfCpf = document.getElementById('transf_cpf');
                var transfCarteiraDigital = document.getElementById('transf_carteira_digital');

                if (transfBanco && sol.transf_banco) {
                    transfBanco.value = sol.transf_banco;
                    // Verificar se é Carteira Digital e atualizar campos
                    if (sol.transf_banco === 'Carteira Digital') {
                        atualizarCamposCarteiraDigital(true);
                        if (transfCarteiraDigital && sol.transf_conta_numero) {
                            transfCarteiraDigital.value = sol.transf_conta_numero;
                        }
                    } else {
                        atualizarCamposCarteiraDigital(false);
                        if (transfAgencia && sol.transf_agencia) transfAgencia.value = sol.transf_agencia;
                        if (transfContaTipo && sol.transf_conta_tipo) transfContaTipo.value = sol.transf_conta_tipo;
                        if (transfContaNumero && sol.transf_conta_numero) transfContaNumero.value = sol.transf_conta_numero;
                    }
                }
                if (transfCpf && sol.transf_cpf) transfCpf.value = sol.transf_cpf;
            }
        }

        // Preencher itens
        if (sol.itens && sol.itens.length > 0) {
            var container = document.getElementById('linhas-container');
            if (container) {
                // Limpar todas as linhas existentes
                container.innerHTML = '';
                count = 0;

                sol.itens.forEach(function(item, index) {
                    if (index === 0) {
                        // Criar primeira linha
                        novaLinha();
                        var primeiraLinha = container.querySelector('.linha-despesa[data-index="0"]');
                        if (primeiraLinha) {
                            preencherLinha(primeiraLinha, item, 0);
                        }
                    } else {
                        // Criar novas linhas
                        novaLinha();
                        var linha = container.querySelector('.linha-despesa[data-index="' + index + '"]');
                        if (linha) {
                            preencherLinha(linha, item, index);
                        }
                    }
                });

                // Atualizar total após um pequeno delay para garantir que os valores foram preenchidos
                setTimeout(function() {
                    if (typeof atualizarTotal === 'function') {
                        atualizarTotal();
                    }
                    if (typeof atualizarContadorItens === 'function') {
                        atualizarContadorItens();
                    }
                    atualizarHabilitacaoDespesa();
                    // Capturar valores iniciais após preencher todos os campos
                    if (typeof obterValoresIniciais === 'function') {
                        valoresIniciais = obterValoresIniciais();
                    }
                }, 500);
            }
        } else {
            // Se não houver itens, capturar valores iniciais após um delay menor
            setTimeout(function() {
                if (typeof obterValoresIniciais === 'function') {
                    valoresIniciais = obterValoresIniciais();
                }
            }, 300);
        }

        function preencherLinha(linha, item, index) {
            var dataDespesa = linha.querySelector('input[name="data_despesa_' + index + '"]');
            var tipoDespesa = linha.querySelector('select[name="tipo_despesa_' + index + '"]');
            var codDespesa = linha.querySelector('select[name="cod_despesa_' + index + '"]');
            var descricao = linha.querySelector('input[name="descricao_' + index + '"]');
            var valor = linha.querySelector('input[name="valor_' + index + '"]');
            var anexoWrapper = linha.querySelector('.anexo-wrapper');

            if (dataDespesa && item.data_despesa) {
                dataDespesa.value = item.data_despesa;
            }
            if (tipoDespesa && item.tipo_despesa) {
                tipoDespesa.value = item.tipo_despesa;
                aplicarAnexoOpcional(linha, item.tipo_despesa);
            }
            if (codDespesa && item.cod_despesa) {
                // Aguardar um pouco para garantir que os códigos foram carregados.
                // Se o código salvo não existir na lista, usar "Outro" e manter editável.
                setTimeout(function() {
                    var optExiste = Array.from(codDespesa.options).some(function(opt) {
                        return opt.value === item.cod_despesa;
                    });
                    if (optExiste) {
                        codDespesa.value = item.cod_despesa;
                    } else {
                        codDespesa.value = 'Outro';
                        var inputOutro = linha.querySelector('input[name="cod_despesa_outro_' + index + '"]');
                        if (inputOutro) {
                            inputOutro.style.display = 'block';
                            inputOutro.value = (item.cod_despesa || '').toString().slice(0, 50);
                        }
                        var optionOutro = codDespesa.querySelector('option[value="Outro"]');
                        if (optionOutro) {
                            optionOutro.textContent = inputOutro && inputOutro.value ? inputOutro.value : 'Outro';
                        }
                    }
                }, 50);
            }
            if (descricao && item.descricao) {
                descricao.value = item.descricao;
            }
            // Preencher valor com delay para garantir que o campo está pronto
            setTimeout(function() {
                var valorEl = linha.querySelector('input[name="valor_' + index + '"]');
                var kmEl = linha.querySelector('input[name="km_' + index + '"]');
                var valorNum = parseFloat(item.valor);
                if (valorEl && !isNaN(valorNum) && valorNum > 0) {
                    valorEl.value = valorNum.toLocaleString('pt-BR', {
                        minimumFractionDigits: 2,
                        maximumFractionDigits: 2
                    });
                    setTimeout(function() {
                        if (typeof atualizarTotal === 'function') {
                            atualizarTotal();
                        }
                    }, 50);
                }
                var kmNum = (item.km !== null && item.km !== undefined && item.km !== '')
                    ? parseFloat(item.km)
                    : NaN;
                if (isNaN(kmNum) && tipoExigeKm(item.tipo_despesa) && !isNaN(valorNum) && valorNum > 0) {
                    kmNum = Math.round((valorNum / 1.10) * 100) / 100;
                }
                if (kmEl && !isNaN(kmNum)) {
                    kmEl.value = kmNum;
                }
                if (tipoExigeKm(item.tipo_despesa) && valorEl) {
                    valorEl.readOnly = true;
                }
            }, 100);

            // Mostrar anexo existente usando o label customizado
            if (anexoWrapper && item.anexo_url) {
                var inputAnexo = anexoWrapper.querySelector('input[type="file"]');
                var anexoInfo = anexoWrapper.querySelector('.anexo-info');
                var nomeArquivo = anexoWrapper.querySelector('.nome-arquivo');
                var customLabel = anexoWrapper.querySelector('.custom-file-label');

                if (inputAnexo && anexoInfo && nomeArquivo) {
                    // IMPORTANTE: Remover obrigatoriedade ANTES de ocultar para evitar erro de validação
                    inputAnexo.removeAttribute('required');
                    // Forçar remoção também via propriedade
                    inputAnexo.required = false;
                    // Marcar como oculto para referência futura
                    inputAnexo.setAttribute('data-anexo-oculto', 'true');
                    var asteriscoAnexo = linha.querySelector('.anexo-required');
                    if (asteriscoAnexo) asteriscoAnexo.style.display = 'none';

                    // Usar label customizado para exibir nome e botão remover dentro da caixa
                    if (customLabel) {
                        var nomeArquivoTexto = item.anexo_nome ? item.anexo_nome.split('/').pop() : 'Anexo existente';
                        customLabel.textContent = '';
                        var spanTexto = document.createElement('span');
                        spanTexto.className = 'custom-file-text';
                        spanTexto.textContent = nomeArquivoTexto;
                        // Permitir abrir em nova aba ao clicar no texto
                        spanTexto.style.cursor = 'pointer';
                        spanTexto.title = 'Clique para visualizar';
                        spanTexto.addEventListener('click', function() {
                            window.open(item.anexo_url, '_blank', 'noopener');
                        });
                        var btnInline = document.createElement('button');
                        btnInline.type = 'button';
                        btnInline.className = 'btn-remover-inline';
                        btnInline.textContent = 'Remover';
                        btnInline.addEventListener('click', function(e) {
                            e.preventDefault();
                            e.stopPropagation();
                            if (anexoInfo) anexoInfo.classList.add('hidden');
                            customLabel.textContent = 'Clique para selecionar um arquivo';
                            customLabel.classList.remove('has-file');
                            inputAnexo.setAttribute('required', 'required');
                            inputAnexo.removeAttribute('data-anexo-oculto');
                            if (asteriscoAnexo) asteriscoAnexo.style.display = 'inline';
                            inputAnexo.value = '';
                        });
                        customLabel.appendChild(spanTexto);
                        customLabel.appendChild(btnInline);
                        customLabel.classList.add('has-file');
                    }

                    // Manter caixa anexo-info oculta (usamos o label)
                    anexoInfo.classList.add('hidden');
                }
            }
        }
    }, 100);
    }
})();

// Função para obter valores iniciais do formulário (quando está editando)
function obterValoresIniciais() {
    var form = document.getElementById('form-reembolso');
    if (!form) return null;

    var valores = {
        centro_custo: form.querySelector('[name="centro_custo"]') ? form.querySelector('[name="centro_custo"]').value : '',
        nome_gestor: form.querySelector('[name="nome_gestor"]') ? form.querySelector('[name="nome_gestor"]').value : '',
        forma_pagamento: form.querySelector('[name="forma_pagamento"]') ? form.querySelector('[name="forma_pagamento"]').value : '',
        pix_chave: form.querySelector('[name="pix_chave"]') ? form.querySelector('[name="pix_chave"]').value : '',
        pix_banco: form.querySelector('[name="pix_banco"]') ? form.querySelector('[name="pix_banco"]').value : '',
        pix_cpf: form.querySelector('[name="pix_cpf"]') ? form.querySelector('[name="pix_cpf"]').value : '',
        transf_banco: form.querySelector('[name="transf_banco"]') ? form.querySelector('[name="transf_banco"]').value : '',
        transf_agencia: form.querySelector('[name="transf_agencia"]') ? form.querySelector('[name="transf_agencia"]').value : '',
        transf_conta_tipo: form.querySelector('[name="transf_conta_tipo"]') ? form.querySelector('[name="transf_conta_tipo"]').value : '',
        transf_conta_numero: form.querySelector('[name="transf_conta_numero"]') ? form.querySelector('[name="transf_conta_numero"]').value : '',
        transf_cpf: form.querySelector('[name="transf_cpf"]') ? form.querySelector('[name="transf_cpf"]').value : '',
        itens: []
    };

    // Capturar valores dos itens
    var linhas = form.querySelectorAll('.linha-despesa');
    linhas.forEach(function(linha, index) {
        var item = {
            data_despesa: linha.querySelector('[name^="data_despesa_"]') ? linha.querySelector('[name^="data_despesa_"]').value : '',
            tipo_despesa: linha.querySelector('[name^="tipo_despesa_"]') ? linha.querySelector('[name^="tipo_despesa_"]').value : '',
            cod_despesa: linha.querySelector('[name^="cod_despesa_"]') ? linha.querySelector('[name^="cod_despesa_"]').value : '',
            descricao: linha.querySelector('[name^="descricao_"]') ? linha.querySelector('[name^="descricao_"]').value : '',
            valor: linha.querySelector('[name^="valor_"]') ? linha.querySelector('[name^="valor_"]').value : '',
            anexo_nome: ''
        };

        // Verificar se há anexo existente
        var anexoInfo = linha.querySelector('.anexo-info:not(.hidden)');
        if (anexoInfo) {
            var nomeArquivo = anexoInfo.querySelector('.nome-arquivo');
            if (nomeArquivo) {
                item.anexo_nome = nomeArquivo.textContent.trim();
            }
        } else {
            var inputAnexo = linha.querySelector('input[type="file"][name^="anexo_"]');
            if (inputAnexo && inputAnexo.files && inputAnexo.files.length > 0) {
                item.anexo_nome = inputAnexo.files[0].name;
            }
        }

        valores.itens.push(item);
    });

    return valores;
}

// Função para obter valores atuais do formulário
function obterValoresAtuais() {
    var form = document.getElementById('form-reembolso');
    if (!form) return null;

    var valores = {
        centro_custo: form.querySelector('[name="centro_custo"]') ? form.querySelector('[name="centro_custo"]').value : '',
        nome_gestor: form.querySelector('[name="nome_gestor"]') ? form.querySelector('[name="nome_gestor"]').value : '',
        forma_pagamento: form.querySelector('[name="forma_pagamento"]') ? form.querySelector('[name="forma_pagamento"]').value : '',
        pix_chave: form.querySelector('[name="pix_chave"]') ? form.querySelector('[name="pix_chave"]').value : '',
        pix_banco: form.querySelector('[name="pix_banco"]') ? form.querySelector('[name="pix_banco"]').value : '',
        pix_cpf: form.querySelector('[name="pix_cpf"]') ? form.querySelector('[name="pix_cpf"]').value : '',
        transf_banco: form.querySelector('[name="transf_banco"]') ? form.querySelector('[name="transf_banco"]').value : '',
        transf_agencia: form.querySelector('[name="transf_agencia"]') ? form.querySelector('[name="transf_agencia"]').value : '',
        transf_conta_tipo: form.querySelector('[name="transf_conta_tipo"]') ? form.querySelector('[name="transf_conta_tipo"]').value : '',
        transf_conta_numero: form.querySelector('[name="transf_conta_numero"]') ? form.querySelector('[name="transf_conta_numero"]').value : '',
        transf_cpf: form.querySelector('[name="transf_cpf"]') ? form.querySelector('[name="transf_cpf"]').value : '',
        itens: []
    };

    // Capturar valores dos itens
    var linhas = form.querySelectorAll('.linha-despesa');
    linhas.forEach(function(linha, index) {
        var item = {
            data_despesa: linha.querySelector('[name^="data_despesa_"]') ? linha.querySelector('[name^="data_despesa_"]').value : '',
            tipo_despesa: linha.querySelector('[name^="tipo_despesa_"]') ? linha.querySelector('[name^="tipo_despesa_"]').value : '',
            cod_despesa: linha.querySelector('[name^="cod_despesa_"]') ? linha.querySelector('[name^="cod_despesa_"]').value : '',
            descricao: linha.querySelector('[name^="descricao_"]') ? linha.querySelector('[name^="descricao_"]').value : '',
            valor: linha.querySelector('[name^="valor_"]') ? linha.querySelector('[name^="valor_"]').value : '',
            anexo_nome: ''
        };

        // Verificar se há anexo existente ou novo
        var anexoInfo = linha.querySelector('.anexo-info:not(.hidden)');
        if (anexoInfo) {
            var nomeArquivo = anexoInfo.querySelector('.nome-arquivo');
            if (nomeArquivo) {
                item.anexo_nome = nomeArquivo.textContent.trim();
            }
        } else {
            var inputAnexo = linha.querySelector('input[type="file"][name^="anexo_"]');
            if (inputAnexo && inputAnexo.files && inputAnexo.files.length > 0) {
                item.anexo_nome = inputAnexo.files[0].name;
            }
        }

        valores.itens.push(item);
    });

    return valores;
}

// Função para comparar valores
function compararValores(inicial, atual) {
    // Comparar campos gerais
    if (inicial.centro_custo !== atual.centro_custo) return false;
    if (inicial.nome_gestor !== atual.nome_gestor) return false;
    if (inicial.forma_pagamento !== atual.forma_pagamento) return false;

    // Comparar campos PIX
    if (inicial.pix_chave !== atual.pix_chave) return false;
    if (inicial.pix_banco !== atual.pix_banco) return false;
    if (inicial.pix_cpf !== atual.pix_cpf) return false;

    // Comparar campos Transferência
    if (inicial.transf_banco !== atual.transf_banco) return false;
    if (inicial.transf_agencia !== atual.transf_agencia) return false;
    if (inicial.transf_conta_tipo !== atual.transf_conta_tipo) return false;
    if (inicial.transf_conta_numero !== atual.transf_conta_numero) return false;
    if (inicial.transf_cpf !== atual.transf_cpf) return false;

    // Comparar itens
    if (inicial.itens.length !== atual.itens.length) return false;

    for (var i = 0; i < inicial.itens.length; i++) {
        var itemInicial = inicial.itens[i];
        var itemAtual = atual.itens[i];

        if (itemInicial.data_despesa !== itemAtual.data_despesa) return false;
        if (itemInicial.tipo_despesa !== itemAtual.tipo_despesa) return false;
        if (itemInicial.cod_despesa !== itemAtual.cod_despesa) return false;
        if (itemInicial.descricao !== itemAtual.descricao) return false;
        if (itemInicial.valor !== itemAtual.valor) return false;
        // Se o anexo mudou (novo arquivo foi selecionado)
        if (itemInicial.anexo_nome !== itemAtual.anexo_nome) return false;
    }

    return true; // Nenhuma alteração detectada
}

// Variável para armazenar valores iniciais
var valoresIniciais = null;

// Interceptar submit do formulário para remover required de campos ocultos
// Executar quando o DOM estiver pronto
document.addEventListener('DOMContentLoaded', function() {
    var form = document.getElementById('form-reembolso');
    if (form) {
        // Se estiver editando, capturar valores iniciais após um delay para garantir que os campos foram preenchidos
        if (TELA.solicitacao) {
        setTimeout(function() {
            valoresIniciais = obterValoresIniciais();
        }, 500); // Aguardar 500ms para garantir que os campos foram preenchidos
        }

        function obterAcaoSubmit(submitter) {
            var acaoEl = document.getElementById('acao-reembolso');
            var acao = 'enviar';
            if (submitter && submitter.getAttribute('data-acao')) {
                acao = submitter.getAttribute('data-acao');
            } else if (acaoEl && acaoEl.value) {
                acao = acaoEl.value;
            }
            if (acaoEl) {
                acaoEl.value = acao;
            }
            return acao;
        }

        ['btn-salvar-rascunho', 'btn-enviar-solicitacao'].forEach(function(btnId) {
            var btn = document.getElementById(btnId);
            if (!btn) return;
            btn.addEventListener('mousedown', function() {
                var acaoEl = document.getElementById('acao-reembolso');
                if (acaoEl) {
                    acaoEl.value = btn.getAttribute('data-acao') || 'enviar';
                }
            });
        });

        function sincronizarStatusAdmin() {
            var statusSelect = document.getElementById('status_descritivo');
            var statusHidden = document.getElementById('status_admin_hidden');
            if (!statusSelect || !statusHidden) return;
            statusSelect.disabled = false;
            statusHidden.disabled = false;
            statusHidden.value = statusSelect.value || '';
        }

        var statusSelectInit = document.getElementById('status_descritivo');
        if (statusSelectInit) {
            statusSelectInit.addEventListener('change', sincronizarStatusAdmin);
            sincronizarStatusAdmin();
        }

        // Usar capture phase e invalid event para interceptar antes da validação
        form.addEventListener('submit', function(e) {
            sincronizarStatusAdmin();
            var submitter = e.submitter;
            var acao = obterAcaoSubmit(submitter);
            var salvarRascunho = acao === 'rascunho';

            if (salvarRascunho) {
                form.querySelectorAll('[required]').forEach(function(el) {
                    el.removeAttribute('required');
                });
                window.reembolsoEnviandoSolicitacao = false;
                window.reembolsoSalvandoRascunho = true;
                var btnRascunho = document.getElementById('btn-salvar-rascunho');
                if (btnRascunho) {
                    btnRascunho.disabled = true;
                    btnRascunho.textContent = 'Salvando rascunho';
                }
                return true;
            }

            window.reembolsoEnviandoSolicitacao = true;

            function itemTemAnexo(linha) {
                var tipoSel = linha.querySelector('select[name^="tipo_despesa_"]');
                var tipo = tipoSel ? tipoSel.value : '';
                if (tipoAnexoOpcional(tipo)) return true;
                var input = linha.querySelector('input[type="file"][name^="anexo_"]');
                if (!input) return false;
                if (input.files && input.files.length > 0) return true;
                return input.hasAttribute('data-anexo-oculto');
            }

            function validarAnexosObrigatorios() {
                var linhas = form.querySelectorAll('.linha-despesa');
                var faltando = [];
                linhas.forEach(function(linha) {
                    var label = linha.querySelector('.custom-file-label');
                    var msg = linha.querySelector('.anexo-erro-msg');
                    if (msg) msg.remove();
                    if (label) label.classList.remove('anexo-erro');
                    if (!itemTemAnexo(linha)) {
                        faltando.push(linha);
                        if (label) label.classList.add('anexo-erro');
                        var inner = linha.querySelector('.campo-anexo-inner') || linha;
                        var erro = document.createElement('div');
                        erro.className = 'anexo-erro-msg';
                        erro.textContent = 'Selecione o anexo deste item.';
                        inner.appendChild(erro);
                    }
                });
                if (faltando.length) {
                    var texto = faltando.length === 1
                        ? 'Falta o anexo de um item de despesa.'
                        : 'Falta o anexo de ' + faltando.length + ' itens de despesa.';
                    if (typeof showError === 'function') {
                        showError(texto);
                    } else {
                        alert(texto);
                    }
                    faltando[0].scrollIntoView({ behavior: 'smooth', block: 'center' });
                    var labelFocus = faltando[0].querySelector('.custom-file-label');
                    if (labelFocus && typeof labelFocus.focus === 'function') {
                        labelFocus.focus();
                    }
                    return false;
                }
                return true;
            }

            if (!validarAnexosObrigatorios()) {
                e.preventDefault();
                if (typeof e.stopImmediatePropagation === 'function') {
                    e.stopImmediatePropagation();
                } else {
                    e.stopPropagation();
                }
                window.reembolsoEnviandoSolicitacao = false;
                if (typeof hideLoading === 'function') hideLoading();
                return false;
            }

            // Manter "Outro" selecionado no front para não quebrar a edição.
            // A substituição pelo código digitado é feita no backend ao salvar.
            var selectsCod = form.querySelectorAll('select[name^="cod_despesa_"]');
            for (var i = 0; i < selectsCod.length; i++) {
                var selectCod = selectsCod[i];
                var idx = (selectCod.name || '').replace('cod_despesa_', '');
                var inputOutro = form.querySelector('input[name="cod_despesa_outro_' + idx + '"]');
                if (selectCod.value === 'Outro') {
                    var codigoLivre = inputOutro ? (inputOutro.value || '').trim() : '';
                    if (!codigoLivre) {
                        e.preventDefault();
                        if (typeof e.stopImmediatePropagation === 'function') {
                            e.stopImmediatePropagation();
                        } else {
                            e.stopPropagation();
                        }
                        alert('Ao selecionar "Outro" em Código no orçamento, informe o código manualmente.');
                        if (inputOutro) inputOutro.focus();
                        return false;
                    }
                }
            }

            // Validar formulário de pagamento antes de submeter
            if (!validarFormularioPagamento()) {
                e.preventDefault();
                return false;
            }

            // Atualizar valores de "Outro" antes de submeter
            var pixBanco = document.getElementById('pix_banco');
            var pixBancoOutro = document.getElementById('pix_banco_outro');
            if (pixBanco && pixBanco.value === 'Outro' && pixBancoOutro && pixBancoOutro.value.trim()) {
                pixBanco.value = pixBancoOutro.value.trim();
            }

            var transfBanco = document.getElementById('transf_banco');
            var transfBancoOutro = document.getElementById('transf_banco_outro');
            if (transfBanco && transfBanco.value === 'Outro' && transfBancoOutro && transfBancoOutro.value.trim()) {
                transfBanco.value = transfBancoOutro.value.trim();
            }

            // Se for Carteira Digital, copiar valor para conta_numero antes de submeter
            var transfCarteiraDigital = document.getElementById('transf_carteira_digital');
            var transfContaNumero = document.getElementById('transf_conta_numero');

            if (transfBanco && transfBanco.value === 'Carteira Digital' && transfCarteiraDigital && transfContaNumero) {
                transfContaNumero.value = transfCarteiraDigital.value;
            }

            // Se estiver editando solicitação rejeitada, verificar se houve alterações
            if (TELA.exigeAlteracao) {
            if (valoresIniciais) {
                var valoresAtuais = obterValoresAtuais();
                if (compararValores(valoresIniciais, valoresAtuais)) {
                    e.preventDefault();
                    e.stopPropagation();

                    // Mostrar modal de alerta
                    var modalAlerta = document.getElementById('modal-sem-alteracoes');
                    if (modalAlerta) {
                        modalAlerta.classList.add('aberto');
                        modalAlerta.setAttribute('aria-hidden', 'false');
                    }

                    return false;
                }
            }
            }

            // Só dispensa o required do anexo quando já existe arquivo salvo neste item
            var inputsAnexo = form.querySelectorAll('input[type="file"][name^="anexo_"]');
            inputsAnexo.forEach(function(input) {
                if (input.hasAttribute('data-anexo-oculto')) {
                    input.removeAttribute('required');
                    input.required = false;
                }
            });
        }, true); // Usar capture phase para executar antes da validação do navegador

        // Também interceptar o evento invalid para prevenir o erro
        form.addEventListener('invalid', function(e) {
            var input = e.target;
            if (input && input.type === 'file' && input.name && input.name.startsWith('anexo_')) {
                e.preventDefault();
                e.stopPropagation();
                if (input.hasAttribute('data-anexo-oculto')) {
                    input.removeAttribute('required');
                    input.required = false;
                    return;
                }
                var linha = input.closest('.linha-despesa');
                var label = linha ? linha.querySelector('.custom-file-label') : null;
                if (label) label.classList.add('anexo-erro');
                if (typeof showError === 'function') {
                    showError('Falta o anexo de um item de despesa.');
                }
                if (linha) linha.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
        }, true);
    }

    // Configurar botão de fechar modal de alerta
    var btnFecharAlerta = document.getElementById('modal-alerta-fechar');
    var modalAlerta = document.getElementById('modal-sem-alteracoes');
    var deveAbrirModalSemAlteracoes = modalAlerta && modalAlerta.getAttribute('data-auto-open') === '1';
    if (deveAbrirModalSemAlteracoes && modalAlerta) {
        modalAlerta.classList.add('aberto');
        modalAlerta.setAttribute('aria-hidden', 'false');
    }
    if (btnFecharAlerta && modalAlerta) {
        btnFecharAlerta.addEventListener('click', function() {
            modalAlerta.classList.remove('aberto');
            modalAlerta.setAttribute('aria-hidden', 'true');
        });

        modalAlerta.addEventListener('click', function(e) {
            if (e.target === modalAlerta) {
                modalAlerta.classList.remove('aberto');
                modalAlerta.setAttribute('aria-hidden', 'true');
            }
        });
    }
});
