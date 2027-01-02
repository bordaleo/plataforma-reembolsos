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

    // Contas em centavos inteiros, como no servidor, que refaz todas elas no envio.
    var CENTAVOS_POR_KM = TELA.centavosPorKm;
    function centesimos(texto) {
        texto = String(texto).trim();
        if (texto.indexOf(',') !== -1) texto = texto.replace(/\./g, '').replace(',', '.');
        // toFixed tira o erro binário: sem ele, 1.005 viraria 1,00 aqui e 1,01 no servidor.
        return Math.round((parseFloat(texto) * 100).toFixed(6));
    }
    function centavosDoKm(kmCentesimos) {
        return Math.round(kmCentesimos * CENTAVOS_POR_KM / 100);
    }
    function formatarCentavos(centavos) {
        return (centavos / 100).toLocaleString('pt-BR', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        });
    }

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
    // Avisa em cada despesa que passa do limite do tipo. Devolve o primeiro aviso; quem recusa é o servidor.
    function conferirLimites() {
        var primeiro = '';
        container.querySelectorAll('.linha-despesa').forEach(function(linha) {
            var tipo = linha.querySelector('select[name^="tipo_despesa_"]');
            var valor = linha.querySelector('input[name^="valor_"]');
            var limite = Object.prototype.hasOwnProperty.call(tiposDespesaFlags, tipo.value) ? tiposDespesaFlags[tipo.value].limite : null;
            var km = linha.querySelector('input[name^="km_"]');
            // O km tirado do valor de um item antigo pode dar um centavo a mais, que o servidor desfaz.
            var centavos = tipoExigeKm(tipo.value) && km && km.value && km.value === valor.dataset.kmDoValor
                ? +valor.dataset.gravado : centesimos(valor.value);
            var texto = limite && centavos > limite
                ? tipo.selectedOptions[0].textContent + ' aceita até R$ ' + formatarCentavos(limite) + ' por despesa.' : '';
            var aviso = linha.querySelector('.limite-aviso');
            if (!aviso && texto) {
                aviso = document.createElement('div');
                aviso.className = 'limite-aviso';
                aviso.setAttribute('role', 'status');
                valor.parentElement.appendChild(aviso);
            }
            if (aviso && aviso.textContent !== texto) aviso.textContent = texto;
            primeiro = primeiro || texto;
        });
        return primeiro;
    }
    function aplicarAnexoOpcional(linha, codigo) {
        var inputAnexo = linha.querySelector('input[name^="anexo_"]');
        var asteriscoAnexo = linha.querySelector('.anexo-required');
        if (!inputAnexo) return;
        // Com comprovante já guardado, exigir outro num campo escondido travava o envio sem avisar.
        if (tipoAnexoOpcional(codigo) || inputAnexo.hasAttribute('data-anexo-oculto')) {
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
            atualizarCodigosDespesa(this.value || null);
        });
    }

    // Listener para E-mail do Aprovador
    if (aprovadorInput) {
        aprovadorInput.addEventListener('input', function() {
            // Forçar mensagem nativa do browser se o domínio for inválido
            atualizarValidadeAprovador();
        });
        aprovadorInput.addEventListener('blur', function() {
            atualizarValidadeAprovador();
        });
    }

    // Estado inicial (preenchidos via servidor/edição)
    atualizarValidadeAprovador();

    var modal = document.getElementById('modal-deslocamento');
    var inputKm = document.getElementById('modal-km');
    var btnModalConfirmar = document.getElementById('modal-confirmar');
    var valorInputRef = null;
    var tipoDespesaRef = null;
    var kmInputRef = null;

    function abrirModalDeslocamento(linha) {
        valorInputRef = linha.querySelector('input[name^="valor_"]');
        tipoDespesaRef = linha.querySelector('select[name^="tipo_despesa_"]');
        kmInputRef = linha.querySelector('input[name^="km_"]');
        inputKm.value = (kmInputRef && kmInputRef.value) ? kmInputRef.value : '';
        abrirJanela('modal-deslocamento');
    }

    // Fechar sem confirmar (botão, Esc ou clique fora) desfaz a escolha de deslocamento.
    modal.addEventListener('fechou', function() {
        if (tipoDespesaRef) {
            tipoDespesaRef.value = '';
            if (kmInputRef) kmInputRef.value = '';
            if (valorInputRef) valorInputRef.readOnly = false;
        }
        tipoDespesaRef = null;
        conferirLimites();
    });

    btnModalConfirmar.addEventListener('click', function() {
        var km = centesimos(inputKm.value);
        if (isNaN(km) || km < 0) {
            inputKm.focus();
            return;
        }
        if (kmInputRef) {
            kmInputRef.value = (km / 100).toFixed(2);
        }
        if (valorInputRef) {
            valorInputRef.value = formatarCentavos(centavosDoKm(km));
            valorInputRef.readOnly = true;
        }
        tipoDespesaRef = null;
        fecharJanela(modal);
        if (typeof atualizarTotal === 'function') atualizarTotal();
    });

    function escrever(campo, texto) {
        campo.value = texto;
        campo.dispatchEvent(new Event('input', { bubbles: true }));
    }

    // A mesma marca que o servidor guarda de cada comprovante. Vazia se o navegador não souber fazer a conta.
    async function digitalDe(arquivo) {
        try {
            var conta = await crypto.subtle.digest('SHA-256', await arquivo.arrayBuffer());
            return Array.from(new Uint8Array(conta), function(b) { return b.toString(16).padStart(2, '0'); }).join('');
        } catch (erro) {
            return '';
        }
    }

    function ehXml(arquivo) {
        return /\.xml$/i.test(arquivo.name) && arquivo.size <= 1000000;
    }

    async function perguntar(inputAnexo, arquivo) {
        var dados = new FormData();
        // De foto e PDF vai só a marca, sem gastar a internet da pessoa.
        if (ehXml(arquivo)) dados.append('anexo', arquivo);
        else dados.append('digital', await digitalDe(arquivo));
        dados.append('pedido', TELA.solicitacao ? TELA.solicitacao.pk : '');
        inputAnexo.form.querySelectorAll('[name="pix_cpf"], [name="transf_cpf"]').forEach(function(campo) {
            if (campo.offsetParent) dados.append('cpf', campo.value); // só o da forma de pagamento escolhida
        });
        dados.append('csrfmiddlewaretoken', inputAnexo.form.csrfmiddlewaretoken.value);
        var resposta = await fetch(inputAnexo.form.dataset.lerNota, { method: 'POST', body: dados });
        return resposta.json();
    }

    function avisar(inputAnexo, classe, texto) {
        var aviso = document.createElement('div');
        aviso.className = 'nota-lida ' + classe;
        aviso.setAttribute('role', 'status');
        aviso.textContent = texto;
        inputAnexo.closest('.campo-anexo-inner').appendChild(aviso);
    }

    // Preenche só o que está vazio com o que a nota diz. Se não der para ler, a pessoa preenche como sempre.
    async function lerNota(inputAnexo) {
        var linha = inputAnexo.closest('.linha-despesa');
        var arquivo = inputAnexo.files[0];
        linha.querySelectorAll('.nota-lida').forEach(function(aviso) { aviso.remove(); });
        // O que veio de outra nota, e ninguém mudou, sai junto com ela.
        linha.querySelectorAll('[data-da-nota]').forEach(function(campo) {
            var daNota = campo.dataset.daNota;
            delete campo.dataset.daNota;
            if (campo.value === daNota && !campo.readOnly) escrever(campo, '');
        });
        if (!arquivo || arquivo.size > 20 * 1024 * 1024) return;
        var ehNota = ehXml(arquivo), vez = vezDoCpf;
        var lendo = document.createElement('div');
        lendo.className = 'form-help nota-lida';
        lendo.setAttribute('role', 'status');
        lendo.textContent = 'Lendo a nota...';
        if (ehNota) inputAnexo.closest('.campo-anexo-inner').appendChild(lendo);
        try {
            var nota = await perguntar(inputAnexo, arquivo);
        } catch (erro) {
            return;
        } finally {
            lendo.remove();
        }
        // Enquanto lia, a pessoa pode ter trocado o arquivo ou tirado a despesa.
        if (inputAnexo.files[0] !== arquivo || !linha.isConnected) return;
        function preencher(campo, texto) {
            // Nem no campo em que a pessoa está, nem na data pela metade, que o navegador diz que está vazia.
            if (!texto || campo.readOnly || campo.value || campo === document.activeElement || campo.validity.badInput) return;
            escrever(campo, texto);
            campo.dataset.daNota = campo.value;
        }
        preencher(linha.querySelector('input[name^="data_despesa_"]'), nota.data);
        preencher(linha.querySelector('input[name^="valor_"]'), nota.valor);
        preencher(linha.querySelector('input[name^="descricao_"]'), nota.emitente && nota.emitente.slice(0, 300));
        if (nota.repetido) avisar(inputAnexo, 'aviso aviso-ambar', nota.repetido + ' É só um aviso: você pode continuar.');
        if (vez === vezDoCpf) avisarDeQuem(inputAnexo, nota);
        if (nota.valor || nota.data) avisar(inputAnexo, 'form-help', 'Na nota: ' + [nota.valor && 'R$ ' + nota.valor, nota.data && nota.data.split('-').reverse().join('/')]
            .filter(Boolean).join(', ') + '. Confira os campos.');
    }

    function avisarDeQuem(inputAnexo, nota) {
        inputAnexo.closest('.linha-despesa').querySelectorAll('.nota-de').forEach(function(aviso) { aviso.remove(); });
        if (nota.nota_de) avisar(inputAnexo, 'nota-de aviso aviso-ambar', nota.nota_de + ' É só um aviso: você pode continuar.');
    }

    // Os avisos de em nome de quem está a nota foram feitos com o CPF anterior: saem, e pergunta de novo.
    var vezDoCpf = 0;
    async function cpfMudou() {
        var vez = ++vezDoCpf;
        document.querySelectorAll('.nota-de').forEach(function(aviso) { aviso.remove(); });
        if (!document.querySelector('.pedir-nota')) return; // a empresa não confere
        for (var inputAnexo of container.querySelectorAll('.input-anexo')) {
            var arquivo = inputAnexo.files[0];
            if (!arquivo || !ehXml(arquivo)) continue;
            try {
                var nota = await perguntar(inputAnexo, arquivo);
            } catch (erro) {
                continue;
            }
            if (vez !== vezDoCpf) return;
            if (inputAnexo.files[0] === arquivo && inputAnexo.isConnected) avisarDeQuem(inputAnexo, nota);
        }
    }
    document.addEventListener('change', function(e) {
        if (['pix_cpf', 'transf_cpf', 'forma_pagamento'].includes(e.target.name)) cpfMudou();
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
                    btnInline.className = 'btn btn-small btn-danger btn-remover-inline';
                    btnInline.textContent = 'Remover';
                    btnInline.addEventListener('click', function(e) {
                        e.preventDefault();
                        e.stopPropagation();
                        inputAnexo.value = '';
                        atualizarExibicaoAnexo();
                        lerNota(inputAnexo);
                    });
                    customLabel.appendChild(spanTexto);
                    customLabel.appendChild(btnInline);
                    customLabel.classList.add('has-file');
                    customLabel.classList.remove('anexo-erro');
                    inputAnexo.closest('.campo-anexo-inner').querySelector('.anexo-erro-msg')?.remove();
                }
            } else if (inputAnexo.mostrarGuardado) {
                inputAnexo.mostrarGuardado(); // a troca foi desfeita: volta o comprovante que está no pedido
            } else {
                if (anexoInfo) anexoInfo.classList.add('hidden'); // manter escondido
                if (customLabel) {
                    customLabel.textContent = 'Escolher comprovante';
                    customLabel.classList.remove('has-file');
                }
            }
        }

        inputAnexo.addEventListener('change', atualizarExibicaoAnexo);
        inputAnexo.addEventListener('change', function() { lerNota(inputAnexo); });

        if (btnRemover) {
            btnRemover.addEventListener('click', function() {
                inputAnexo.value = '';
                lerNota(inputAnexo);
                if (anexoInfo) anexoInfo.classList.add('hidden');
                if (customLabel) {
                    customLabel.textContent = 'Escolher comprovante';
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
            conferirLimites();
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

    // Liga cada rótulo ao campo dele, para o leitor de tela e para o clique.
    function ligarRotulos(linha) {
        linha.querySelectorAll('label:not([for])').forEach(function(rotulo) {
            var campo = rotulo.parentElement.querySelector('input, select');
            campo.id = campo.id || 'campo-' + campo.name;
            rotulo.htmlFor = campo.id;
        });
    }
    document.querySelectorAll('.linha-despesa').forEach(ligarRotulos);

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
            '<div class="form-group"><label>Data da despesa <span class="required">*</span></label><input type="date" name="data_despesa_' + count + '" required class="form-control" max="' + dataMaxima + '"></div>' +
            '<div class="form-group"><label>Tipo de despesa <span class="required">*</span></label><select name="tipo_despesa_' + count + '" required class="form-control"><option value="">Selecione...</option>' + optsTipo + '</select></div>' +
            '<div class="form-group"><label>Código no orçamento <span class="required">*</span></label><select name="cod_despesa_' + count + '" required class="form-control"><option value="">Selecione...</option>' + optsCod + '<option value="Outro">Outro</option></select><input type="text" name="cod_despesa_outro_' + count + '" class="form-control" aria-label="Outro código no orçamento" placeholder="Digite o código no orçamento" maxlength="50" style="display: none;"></div>' +
            '<div class="form-group-desc-valor-linha"><div class="desc-valor-campos"><div class="campo-desc-inner"><label>Descrição <span class="required">*</span></label><input type="text" name="descricao_' + count + '" placeholder="Descrição do item" required class="form-control desc-input" maxlength="300"></div><div class="campo-valor-inner"><label>Valor (R$) <span class="required">*</span></label><input type="text" name="valor_' + count + '" step="0.01" min="0" placeholder="0,00" required class="form-control"><input type="hidden" name="km_' + count + '" value=""></div><div class="campo-anexo-inner"><label>Comprovante <span class="anexo-required required">*</span></label><div class="anexo-wrapper"><input type="file" name="anexo_' + count + '" accept=".pdf,.jpg,.jpeg,.jfif,.png,.gif,.bmp,.webp,.tif,.tiff,.xml" required class="input-anexo form-control" id="anexo-input-' + count + '"><label for="anexo-input-' + count + '" class="custom-file-label" id="anexo-label-' + count + '">Escolher comprovante</label><div class="anexo-info hidden" id="anexo-info-' + count + '"><span class="nome-arquivo"></span><button type="button" class="btn btn-small btn-danger btn-remover-arquivo">Remover</button></div></div></div></div><div class="char-counter char-counter-desc"><span class="char-count">0</span>/300 caracteres</div></div>' +
            '<div class="acoes-linha-container"><button type="button" class="btn btn-small btn-danger btn-remover">Remover despesa</button></div>';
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
        ligarRotulos(div);
        // Atualizar data máxima após adicionar nova linha
        atualizarDataMaxima();
        count++;
    }

    // O envio com despesas demais voltaria do servidor sem os comprovantes escolhidos.
    function cabeMais(quantas) {
        var cabe = container.querySelectorAll('.linha-despesa').length + quantas <= TELA.maisDespesas;
        if (!cabe) showError(TELA.avisoDeDespesas);
        return cabe;
    }

    // O mesmo com os comprovantes: recusar aqui evita enviar tudo à toa e escolher os arquivos de novo.
    function cabemOsArquivos() {
        var soma = 0;
        container.querySelectorAll('.input-anexo').forEach(function(campo) {
            if (campo.files[0]) soma += campo.files[0].size;
        });
        var cabem = !TELA.maiorEnvio || soma <= TELA.maiorEnvio;
        if (!cabem) showError(TELA.avisoDoTamanho);
        return cabem;
    }

    btnAdd.addEventListener('click', function() {
        if (!cabeMais(1)) return;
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
                counterDiv.style.color = 'var(--perigo)';
                counterDiv.style.fontWeight = 'bold';
                if (len === 300 && !input.dataset.warned) {
                    input.dataset.warned = 'true';
                    alert('Atenção: Você atingiu o limite de 300 caracteres para a descrição.');
                }
            } else if (len >= 280) {
                counterDiv.style.color = 'var(--ambar)';
            } else {
                counterDiv.style.color = '';
                counterDiv.style.fontWeight = 'normal';
                delete input.dataset.warned;
            }
        }

        input.addEventListener('input', updateCounter);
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

            // Os dígitos são os centavos; formata com ponto para milhares e vírgula para decimais
            e.target.value = formatarCentavos(parseInt(valor, 10));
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
            total += centesimos(input.value) || 0;
        });
        var el = document.getElementById('valor-total');
        if (el) el.textContent = 'R$ ' + formatarCentavos(total);
        conferirLimites();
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
    // O botão Voltar devolve os valores sem avisar os campos.
    window.addEventListener('pageshow', function() {
        var sol = TELA.solicitacao;
        // Com despesa guardada, as linhas são refeitas com o que está no pedido.
        if (!sol || !(sol.itens.length || sol.proximo_item)) container.querySelectorAll('.linha-despesa').forEach(function(linha) {
            var tipo = linha.querySelector('select[name^="tipo_despesa_"]');
            // O navegador não devolve o km, que é escondido: escolher o tipo de novo abre a janela que pergunta.
            if (tipoExigeKm(tipo.value) && !linha.querySelector('input[name^="km_"]').value) tipo.value = '';
            aplicarAnexoOpcional(linha, tipo.value);
        });
        atualizarTotal();
    });

    // Controle de forma de pagamento
    var formaPagamento = document.getElementById('forma_pagamento');
    var camposPix = document.getElementById('campos-pix');
    var camposTransferencia = document.getElementById('campos-transferencia');

    // No pedido antigo, o financeiro pode salvar o resto sem preencher o que já estava em branco.
    function exige(campo) {
        return !TELA.podemFaltar.includes(campo.id);
    }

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
            if (transfCarteiraDigital) transfCarteiraDigital.required = exige(transfCarteiraDigital);
        } else {
            if (agenciaGroup) agenciaGroup.style.display = 'block';
            if (contaTipoGroup) contaTipoGroup.style.display = 'block';
            if (contaNumeroGroup) contaNumeroGroup.style.display = 'block';
            if (carteiraDigitalGroup) carteiraDigitalGroup.style.display = 'none';
            if (transfAgencia) transfAgencia.required = exige(transfAgencia);
            if (transfContaTipo) transfContaTipo.required = exige(transfContaTipo);
            if (transfContaNumero) transfContaNumero.required = exige(transfContaNumero);
            if (transfCarteiraDigital) transfCarteiraDigital.removeAttribute('required');
        }
    }

    function atualizarCamposPagamento() {
        var forma = formaPagamento ? formaPagamento.value : '';

        if (forma === 'PIX') {
            if (camposPix) camposPix.style.display = 'grid';
            if (camposTransferencia) camposTransferencia.style.display = 'none';
            // Tornar campos PIX obrigatórios
            var pixChave = document.getElementById('pix_chave');
            var pixBanco = document.getElementById('pix_banco');
            var pixCpf = document.getElementById('pix_cpf');
            if (pixChave) pixChave.required = exige(pixChave);
            if (pixBanco) pixBanco.required = exige(pixBanco);
            if (pixCpf) pixCpf.required = exige(pixCpf);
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
            if (camposTransferencia) camposTransferencia.style.display = 'grid';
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
            if (transfBanco) transfBanco.required = exige(transfBanco);
            if (transfCpf) transfCpf.required = exige(transfCpf);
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
        atualizarCampoOutroPix();
        atualizarCampoOutroTransf();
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
            if (isOutro && exige(pixBancoOutro) && formaPagamento && formaPagamento.value === 'PIX') {
                pixBancoOutro.setAttribute('required', 'required');
            } else {
                pixBancoOutro.removeAttribute('required');
            }
            if (!isOutro) pixBancoOutro.value = '';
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
            if (isOutro && exige(transfBancoOutro) && formaPagamento && formaPagamento.value === 'TRANSFERENCIA') {
                transfBancoOutro.setAttribute('required', 'required');
            } else {
                transfBancoOutro.removeAttribute('required');
            }
            if (!isOutro) transfBancoOutro.value = '';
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
        trocarOutroPorCarteira(transfBanco, document.getElementById('transf_banco_outro'));
    }

    // Garantir que os campos estejam ocultos inicialmente
    if (camposPix) camposPix.style.display = 'none';
    if (camposTransferencia) camposTransferencia.style.display = 'none';
    validarCpfCnpjEmTempoReal();

    if (formaPagamento) {
        formaPagamento.addEventListener('change', atualizarCamposPagamento);
        formaPagamento.addEventListener('change', validarCpfCnpjEmTempoReal);
    }
    // O botão Voltar devolve a forma e o banco escolhidos, mas não mostra os campos deles.
    window.addEventListener('pageshow', atualizarCamposPagamento);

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
                    }
                    atualizarCampoOutroPix();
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
                    }
                    atualizarCampoOutroTransf();
                    atualizarCamposCarteiraDigital(transfBanco.value === 'Carteira Digital');
                }

                if (transfAgencia && perfilData.agencia) transfAgencia.value = perfilData.agencia;
                if (transfContaTipo && perfilData.conta_tipo) transfContaTipo.value = perfilData.conta_tipo;
                // Na carteira digital, o cadastro guarda a chave no lugar do número da conta.
                var ondeVai = perfilData.banco_transf === 'Carteira Digital'
                    ? document.getElementById('transf_carteira_digital') : transfContaNumero;
                if (ondeVai && perfilData.conta_numero) ondeVai.value = perfilData.conta_numero;
                if (transfCpf && perfilData.cpf_transferencia) transfCpf.value = perfilData.cpf_transferencia;
                if (transfBancoOutro) transfBancoOutro.dispatchEvent(new Event('change')); // "carteira digital" pede a chave
            }

            cpfMudou(); // trocar por aqui não dispara "change"

            // Feedback visual
            btnUsarDadosPerfil.textContent = '✓ Dados preenchidos!';
            setTimeout(function() {
                btnUsarDadosPerfil.textContent = '📋 Usar dados do perfil';
            }, 2000);
        });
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

    // O financeiro pode corrigir um pedido antigo sem trocar o documento que já estava nele.
    function validarCPFCNPJ(valor) {
        return documentoValido(valor) || TELA.documentoAntigo[formaPagamento.value] === valor;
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
        var submitBtn = document.getElementById('btn-enviar-solicitacao');
        var forma = formaPagamento ? formaPagamento.value : '';
        var invalido = false;

        var pixCpf = document.getElementById('pix_cpf');
        var transfCpf = document.getElementById('transf_cpf');

        if (forma === 'PIX') {
            if (pixCpf && pixCpf.value.trim() && !validarCPFCNPJ(pixCpf.value)) {
                atualizarErroCpfCnpj(pixCpf, DOCUMENTO_INVALIDO);
                invalido = true;
            } else {
                atualizarErroCpfCnpj(pixCpf, '');
            }
            atualizarErroCpfCnpj(transfCpf, '');
        } else if (forma === 'TRANSFERENCIA') {
            if (transfCpf && transfCpf.value.trim() && !validarCPFCNPJ(transfCpf.value)) {
                atualizarErroCpfCnpj(transfCpf, DOCUMENTO_INVALIDO);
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

            if (!pixChave || (!pixChave.value.trim() && exige(pixChave))) {
                alert('Por favor, preencha a Chave PIX.');
                if (pixChave) pixChave.focus();
                return false;
            }

            if (!pixBanco || (!pixBanco.value && exige(pixBanco))) {
                alert('Por favor, selecione o banco.');
                if (pixBanco) pixBanco.focus();
                return false;
            }

            if (pixBanco.value === 'Outro') {
                var pixBancoOutro = document.getElementById('pix_banco_outro');
                if (!pixBancoOutro || (!pixBancoOutro.value.trim() && exige(pixBancoOutro))) {
                    alert('Por favor, digite o nome do banco.');
                    if (pixBancoOutro) pixBancoOutro.focus();
                    return false;
                }
            }

            if (!pixCpf || (!pixCpf.value.trim() && exige(pixCpf))) {
                alert('Por favor, preencha o CPF/CNPJ.');
                if (pixCpf) pixCpf.focus();
                return false;
            }

            if (pixCpf.value.trim() && !validarCPFCNPJ(pixCpf.value)) {
                alert(DOCUMENTO_INVALIDO);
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

            if (!transfBanco || (!transfBanco.value && exige(transfBanco))) {
                alert('Por favor, selecione o banco.');
                if (transfBanco) transfBanco.focus();
                return false;
            }

            if (transfBanco.value === 'Outro') {
                var transfBancoOutro = document.getElementById('transf_banco_outro');
                if (!transfBancoOutro || (!transfBancoOutro.value.trim() && exige(transfBancoOutro))) {
                    alert('Por favor, digite o nome do banco.');
                    if (transfBancoOutro) transfBancoOutro.focus();
                    return false;
                }
            }

            var isCarteiraDigital = transfBanco.value === 'Carteira Digital';

            if (isCarteiraDigital) {
                // Para Carteira Digital, validar apenas o campo de chave
                if (!transfCarteiraDigital || (!transfCarteiraDigital.value.trim() && exige(transfCarteiraDigital))) {
                    alert('Por favor, preencha a chave (E-mail, CPF ou Telefone).');
                    if (transfCarteiraDigital) transfCarteiraDigital.focus();
                    return false;
                }
            } else {
                // Para banco tradicional, validar agência, conta e CPF
                if (!transfAgencia || (!transfAgencia.value.trim() && exige(transfAgencia))) {
                    alert('Por favor, preencha a agência.');
                    if (transfAgencia) transfAgencia.focus();
                    return false;
                } else if (transfAgencia.value.trim()) {
                    // Validar formato da agência: 4 a 5 dígitos (com ou sem hífen)
                    var agenciaNumeros = digitosDoBanco(transfAgencia.value);
                    if (agenciaNumeros.length < 4 || agenciaNumeros.length > 5) {
                        alert('Agência deve ter 4 a 5 dígitos.');
                        if (transfAgencia) transfAgencia.focus();
                        return false;
                    }
                }

                if (!transfContaTipo || (!transfContaTipo.value.trim() && exige(transfContaTipo))) {
                    alert('Por favor, selecione o tipo de conta.');
                    if (transfContaTipo) transfContaTipo.focus();
                    return false;
                }

                if (!transfContaNumero || (!transfContaNumero.value.trim() && exige(transfContaNumero))) {
                    alert('Por favor, preencha o número da conta.');
                    if (transfContaNumero) transfContaNumero.focus();
                    return false;
                } else if (transfContaNumero.value.trim()) {
                    // Validar formato da conta: 5 a 13 dígitos (com ou sem hífen)
                    var contaNumeros = digitosDoBanco(transfContaNumero.value);
                    if (contaNumeros.length < 5 || contaNumeros.length > 13) {
                        alert('Conta deve ter 5 a 13 dígitos.');
                        if (transfContaNumero) transfContaNumero.focus();
                        return false;
                    }
                }
            }

            if (!transfCpf || (!transfCpf.value.trim() && exige(transfCpf))) {
                alert('Por favor, preencha o CPF/CNPJ.');
                if (transfCpf) transfCpf.focus();
                return false;
            }

            if (transfCpf.value.trim() && !validarCPFCNPJ(transfCpf.value)) {
                alert(DOCUMENTO_INVALIDO);
                if (transfCpf) transfCpf.focus();
                return false;
            }

        }

        return true;
    }

    // Pré-preencher com o pedido guardado ou, se o envio foi recusado, com o que a pessoa digitou
    if (TELA.solicitacao) {
    setTimeout(function() {
        var sol = TELA.solicitacao;

        // Preencher nome do gestor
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

        atualizarValidadeAprovador();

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
                    }
                    atualizarCampoOutroPix();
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

                var transfBancoOutro = document.getElementById('transf_banco_outro');
                var ehCarteira = sol.transf_banco === 'Carteira Digital';
                if (transfBanco && sol.transf_banco) {
                    transfBanco.value = sol.transf_banco;
                    if (transfBanco.value !== sol.transf_banco) {
                        transfBanco.value = 'Outro';
                        if (transfBancoOutro) transfBancoOutro.value = sol.transf_banco;
                    }
                    atualizarCampoOutroTransf();
                }
                atualizarCamposCarteiraDigital(ehCarteira);
                if (ehCarteira) {
                    if (transfCarteiraDigital) transfCarteiraDigital.value = sol.transf_conta_numero;
                } else {
                    if (transfAgencia) transfAgencia.value = sol.transf_agencia;
                    if (transfContaTipo) transfContaTipo.value = sol.transf_conta_tipo;
                    if (transfContaNumero) transfContaNumero.value = sol.transf_conta_numero;
                }
                if (transfCpf && sol.transf_cpf) transfCpf.value = sol.transf_cpf;
                if (transfBancoOutro) transfBancoOutro.dispatchEvent(new Event('change')); // "carteira digital" pede a chave
            }
        }

        // Preencher itens
        if (sol.itens && (sol.itens.length > 0 || sol.proximo_item)) {
            var container = document.getElementById('linhas-container');
            if (container) {
                // Limpar todas as linhas existentes
                container.innerHTML = '';
                sol.itens.forEach(function(item) {
                    // O número da linha diz ao servidor de qual item é o comprovante já guardado.
                    count = item.indice;
                    novaLinha();
                    preencherLinha(container.lastElementChild, item, item.indice);
                });
                // E item novo não pode repetir o número de um guardado: ficaria com o comprovante dele.
                count = Math.max(count, sol.proximo_item);
                if (!sol.itens.length) novaLinha();

                // Atualizar total após um pequeno delay para garantir que os valores foram preenchidos
                setTimeout(function() {
                    if (typeof atualizarTotal === 'function') {
                        atualizarTotal();
                    }
                    if (typeof atualizarContadorItens === 'function') {
                        atualizarContadorItens();
                    }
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

        // Sem este aviso, o servidor manteria no item o comprovante que a pessoa tirou.
        function retirarComprovante(linha, index) {
            var campo = document.createElement('input');
            campo.type = 'hidden';
            campo.name = 'remover_anexo_' + index;
            campo.value = '1';
            linha.appendChild(campo);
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
                descricao.dispatchEvent(new Event('input'));
            }
            // Preencher valor com delay para garantir que o campo está pronto
            setTimeout(function() {
                var valorEl = linha.querySelector('input[name="valor_' + index + '"]');
                var kmEl = linha.querySelector('input[name="km_' + index + '"]');
                var valorCentavos = centesimos(item.valor);
                var gravadoA = TELA.solicitacao.centavos_por_km;
                var naoDaParaSaber = gravadoA && (gravadoA !== CENTAVOS_POR_KM || !TELA.solicitacao.km_sai_do_valor);
                if (tipoExigeKm(item.tipo_despesa) && item.km === null && naoDaParaSaber) {
                    // Sem o km guardado, e com outro valor do km ou num rascunho nunca enviado, não dá para saber a
                    // distância: escolher o tipo de novo abre a janela que pergunta.
                    linha.querySelector('select[name^="tipo_despesa_"]').value = '';
                } else if (tipoExigeKm(item.tipo_despesa)) {
                    // Pedidos antigos não guardavam o km: ele sai do valor.
                    var km = item.km !== null
                        ? centesimos(item.km)
                        : Math.round(valorCentavos * 100 / CENTAVOS_POR_KM);
                    if (kmEl && (km > 0 || item.km !== null)) kmEl.value = (km / 100).toFixed(2);
                    if (valorEl) valorEl.readOnly = true;
                    if (item.km === null && kmEl && valorEl) {
                        valorEl.dataset.kmDoValor = kmEl.value;
                        valorEl.dataset.gravado = valorCentavos;
                    }
                    if (!TELA.mantemValor) valorCentavos = centavosDoKm(km);
                }
                if (valorEl && (valorCentavos > 0 || item.km !== null)) {
                    valorEl.value = formatarCentavos(valorCentavos);
                    setTimeout(function() {
                        if (typeof atualizarTotal === 'function') {
                            atualizarTotal();
                        }
                    }, 50);
                }
            }, 100);

            if (item.anexo_removido) retirarComprovante(linha, index);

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
                    inputAnexo.mostrarGuardado = function() {
                        if (!customLabel) return;
                        var nomeArquivoTexto = item.anexo_nome ? item.anexo_nome.split('/').pop() : 'Comprovante guardado';
                        customLabel.textContent = '';
                        var linkArquivo = document.createElement('a');
                        linkArquivo.className = 'custom-file-text';
                        linkArquivo.textContent = nomeArquivoTexto;
                        linkArquivo.title = 'Abrir o comprovante';
                        linkArquivo.href = item.anexo_url;
                        linkArquivo.target = '_blank';
                        linkArquivo.rel = 'noopener';
                        var btnInline = document.createElement('button');
                        btnInline.type = 'button';
                        btnInline.className = 'btn btn-small btn-danger btn-remover-inline';
                        btnInline.textContent = 'Remover';
                        btnInline.addEventListener('click', function(e) {
                            e.preventDefault();
                            e.stopPropagation();
                            if (anexoInfo) anexoInfo.classList.add('hidden');
                            customLabel.textContent = 'Escolher comprovante';
                            customLabel.classList.remove('has-file');
                            inputAnexo.removeAttribute('data-anexo-oculto');
                            inputAnexo.mostrarGuardado = null;
                            inputAnexo.value = '';
                            aplicarAnexoOpcional(linha, tipoDespesa ? tipoDespesa.value : '');
                            retirarComprovante(linha, index);
                        });
                        customLabel.appendChild(linkArquivo);
                        customLabel.appendChild(btnInline);
                        customLabel.classList.add('has-file');
                    };
                    inputAnexo.mostrarGuardado();

                    // Manter caixa anexo-info oculta (usamos o label)
                    anexoInfo.classList.add('hidden');
                }
            }
        }
    }, 100);
    }
    var form = document.getElementById('form-reembolso');
    if (form) {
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
            // Motivo e data só aparecem, e só são exigidos, na situação que os usa.
            document.querySelectorAll('[data-situacao]').forEach(function(grupo) {
                var usa = grupo.dataset.situacao.split(' ').indexOf(statusSelect.value) >= 0;
                grupo.hidden = !usa;
                grupo.querySelector('input, textarea').required = usa;
            });
        }

        var statusSelectInit = document.getElementById('status_descritivo');
        if (statusSelectInit) {
            statusSelectInit.addEventListener('change', sincronizarStatusAdmin);
            sincronizarStatusAdmin();
        }

        // Enter acionaria o primeiro botão, que salva o rascunho e sai da tela no meio do preenchimento.
        if (document.getElementById('btn-salvar-rascunho')) {
            form.addEventListener('keydown', function(e) {
                if (e.key === 'Enter' && e.target.tagName === 'INPUT' && e.target.type !== 'file') e.preventDefault();
            });
        }

        // Sem internet ou sem sessão, o envio trocaria de página e o que foi preenchido se perderia.
        async function podeEnviar() {
            var espera = new AbortController();
            var relogio = setTimeout(function() { espera.abort(); }, 15000);
            try {
                var resposta = await fetch(form.dataset.sessao, { cache: 'no-store', signal: espera.signal });
                if (!resposta.ok) throw new Error(resposta.status);
                var sessao = await resposta.json();
            } catch (erro) {
                showError('Sem conexão com a plataforma. O que você preencheu continua aqui: tente de novo daqui a pouco.');
                return false;
            } finally {
                clearTimeout(relogio);
            }
            if (String(sessao.pessoa) !== document.body.dataset.pessoa) {
                showError(sessao.pessoa
                    ? 'Outra pessoa entrou neste navegador. Para enviar, entre com a sua conta em outra aba e volte aqui.'
                    : 'Sua sessão terminou. Entre de novo em outra aba e volte aqui para enviar: o que você preencheu continua nesta tela.');
                return false;
            }
            form.csrfmiddlewaretoken.value = sessao.csrf;
            return true;
        }

        var conferindo = false;
        var liberado = false;
        var enviado = false;
        var textoDoRascunho = '';
        var botaoUsado = null;
        // O financeiro, em Modificar, não acha em Meus reembolsos o pedido de outra pessoa.
        var ONDE_CONFERIR = document.getElementById('btn-salvar-rascunho')
            ? 'Antes de enviar de novo, ' + (form.editar_id
                ? 'abra o pedido em Meus reembolsos e veja se a mudança está lá.'
                : 'veja em Meus reembolsos se ele está lá.')
            : 'Antes de salvar de novo, abra o pedido outra vez e veja se a mudança está lá.';

        function soltarRascunho() {
            var botao = document.getElementById('btn-salvar-rascunho');
            if (!botao || !textoDoRascunho) return;
            botao.disabled = false;
            botao.textContent = textoDoRascunho;
        }

        // Navegador antigo não tem requestSubmit nem diz qual botão foi usado.
        function enviarAgora(botao) {
            var acaoEl = document.getElementById('acao-reembolso');
            botao = botao || document.getElementById(acaoEl && acaoEl.value === 'rascunho' ? 'btn-salvar-rascunho' : 'btn-enviar-solicitacao')
                || form.querySelector('[type="submit"]');
            botaoUsado = botao;
            liberado = true;
            if (form.requestSubmit) form.requestSubmit(botao);
            else botao.click();
            liberado = false;
        }

        function envioParado() {
            if (!enviado) return;
            enviado = false;
            esquecerDemora();
            hideLoading();
            soltarRascunho();
            botaoUsado.focus({ preventScroll: true }); // ao fechar o aviso, volta aqui
            showInfo('O envio parou, mas o pedido pode ter sido gravado. ' + ONDE_CONFERIR, 0);
        }
        // Quem para pelo próprio navegador. Os mais antigos não avisam: neles fica o botão da espera.
        // Só vale a parada deste envio, e não a de outra tela que estivesse abrindo.
        if (window.navigation) window.navigation.addEventListener('navigate', function(e) {
            if (enviado && e.formData) e.signal.addEventListener('abort', envioParado);
        });

        function avisarDemora() {
            var caixa = document.querySelector('#loading-overlay .loading-box');
            showLoading('Ainda enviando. Comprovantes grandes demoram. Não feche nem recarregue esta página.');
            var parar = document.createElement('button');
            parar.type = 'button';
            parar.id = 'parar-envio';
            parar.className = 'btn';
            parar.textContent = 'Parar o envio';
            parar.addEventListener('click', function() {
                window.stop(); // sem isto o envio continuaria, e um segundo clique faria outro pedido
                envioParado();
            });
            caixa.appendChild(parar);
            // O próximo Tab chega ao botão, e um Enter sem querer não para nada.
            caixa.tabIndex = -1;
            caixa.focus();
        }

        function esquecerDemora() {
            clearTimeout(demora);
            var parar = document.getElementById('parar-envio');
            if (parar) parar.remove();
        }

        // Por último, com o envio já conferido. A marca fica nesta tela do histórico, para quem voltar a ela.
        var demora = null;
        window.addEventListener('submit', function(e) {
            if (e.target !== form || e.defaultPrevented) return;
            // Antes de tudo: isto encerra o que ainda estivesse carregando, como um clique em Sair.
            history.replaceState(Object.assign({}, history.state, { pedidoEnviado: true }), '');
            enviado = true;
            // Comprovante grande em rede lenta leva minutos, e daqui não dá para saber se ainda está subindo.
            clearTimeout(demora);
            demora = setTimeout(avisarDemora, 60000);
        });

        // Usar capture phase e invalid event para interceptar antes da validação
        form.addEventListener('submit', function(e) {
            if (!liberado) {
                e.preventDefault();
                e.stopImmediatePropagation();
                if (conferindo || enviado || !cabeMais(0) || !cabemOsArquivos()) return;
                conferindo = true;
                showLoading('Enviando...');
                var botao = e.submitter;
                podeEnviar().then(function(pode) {
                    conferindo = false;
                    if (pode) enviarAgora(botao);
                    if (!enviado) hideLoading();
                });
                return;
            }
            sincronizarStatusAdmin();
            var submitter = e.submitter;
            var acao = obterAcaoSubmit(submitter);
            var salvarRascunho = acao === 'rascunho';

            if (salvarRascunho) {
                var btnRascunho = document.getElementById('btn-salvar-rascunho');
                if (btnRascunho) {
                    btnRascunho.disabled = true;
                    textoDoRascunho = btnRascunho.textContent;
                    btnRascunho.textContent = 'Salvando rascunho';
                }
                return true;
            }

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
                        ? 'Falta o comprovante de uma despesa.'
                        : 'Falta o comprovante de ' + faltando.length + ' despesas.';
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
                if (typeof hideLoading === 'function') hideLoading();
                return false;
            }

            // O financeiro pode salvar um pedido antigo que já estava acima: nele, só o servidor sabe dizer.
            var acimaDoLimite = TELA.mantemValor ? '' : conferirLimites();
            if (acimaDoLimite) {
                e.preventDefault();
                e.stopImmediatePropagation();
                showError(acimaDoLimite);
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

            // Só dispensa o required do anexo quando já existe arquivo salvo neste item
            var inputsAnexo = form.querySelectorAll('input[type="file"][name^="anexo_"]');
            inputsAnexo.forEach(function(input) {
                if (input.hasAttribute('data-anexo-oculto')) {
                    input.removeAttribute('required');
                    input.required = false;
                }
            });
        }, true); // Usar capture phase para executar antes da validação do navegador

        // O botão Voltar traz a tela preenchida como antes do envio: enviar de novo criaria outro pedido.
        window.addEventListener('pageshow', function(e) {
            enviado = false;
            esquecerDemora();
            if (!history.state || !history.state.pedidoEnviado) return;
            var abertura = performance.getEntriesByType('navigation')[0];
            if (!e.persisted && abertura && abertura.type !== 'back_forward') { // aberta de novo, em branco
                history.replaceState(Object.assign({}, history.state, { pedidoEnviado: false }), '');
                return;
            }
            soltarRascunho();
            showInfo('Você voltou para um formulário que pode já ter sido gravado. ' + ONDE_CONFERIR, 0);
        });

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
                    showError('Falta o comprovante de uma despesa.');
                }
                if (linha) linha.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
        }, true);
    }
})();
