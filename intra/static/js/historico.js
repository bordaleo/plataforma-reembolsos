// Tabelas, filtros e dados do solicitante das duas telas de últimos reembolsos.

// Controle de exibição das tabelas
function mostrarTabela(tabelaId, recarregar) {
    // Esconder todas as tabelas
    document.querySelectorAll('.tabela-container').forEach(function(tabela) {
        tabela.classList.remove('ativa');
    });
    // Remover classe ativo de todos os botões
    document.querySelectorAll('.btn-tabela').forEach(function(btn) {
        btn.classList.remove('ativo');
    });
    // Mostrar tabela selecionada
    var tabela = document.getElementById('tabela-' + tabelaId);
    if (tabela) {
        tabela.classList.add('ativa');
    }
    // Adicionar classe ativo ao botão correspondente
    var btn = document.getElementById('btn-' + tabelaId);
    if (btn) {
        btn.classList.add('ativo');
    }

    // Mostrar formulário de filtros quando uma tabela é selecionada
    var filtersCard = document.getElementById('filters-card');
    if (filtersCard) {
        filtersCard.style.display = 'block';
    }

    // Atualizar o formulário de filtros para incluir a tabela atual
    var formFiltros = document.getElementById('filters-form');
    if (formFiltros) {
        // Adicionar campo hidden com a tabela atual
        var inputTabela = formFiltros.querySelector('input[name="tabela_atual"]');
        if (inputTabela) {
            inputTabela.value = tabelaId;
        } else {
            var hiddenInput = document.createElement('input');
            hiddenInput.type = 'hidden';
            hiddenInput.name = 'tabela_atual';
            hiddenInput.value = tabelaId;
            formFiltros.appendChild(hiddenInput);
        }
    }

    // Atualizar o select de status baseado na tabela atual
    atualizarStatusSelect(tabelaId);

    // Apenas recarregar se explicitamente solicitado (ao clicar no botão) e se a tabela mudou
    if (recarregar !== false) {
        var urlParams = new URLSearchParams(window.location.search);
        var tabelaAtualUrl = urlParams.get('tabela_atual');
        var statusAtual = urlParams.get('status');

        // Só recarregar se a tabela mudou ou se há filtro de status que precisa ser removido
        if (tabelaAtualUrl !== tabelaId || statusAtual) {
            // Mostrar mensagem de carregamento
            showLoading('Carregando tabela...');

            urlParams.set('tabela_atual', tabelaId);
            urlParams.delete('status'); // Remover filtro de status ao trocar de tabela
            // Manter outros filtros (data_inicio, data_fim, centro_custo, tipo_despesa, id)
            window.location.href = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '');
            return; // Parar execução aqui para evitar atualizar o select
        }
    }
}

// Função para atualizar o select de status baseado na tabela atual
function atualizarStatusSelect(tabelaId) {
    var statusSelect = document.getElementById('status');
    if (!statusSelect) return;

    // Limpar opções atuais (exceto "Todos")
    while (statusSelect.options.length > 1) {
        statusSelect.remove(1);
    }

    // Adicionar opções baseadas na tabela
    var opcoes = [];
    if (tabelaId === 'concluidos') {
        opcoes = [['CONCLUIDO', 'Concluído']];
    } else if (tabelaId === 'rejeitados') {
        opcoes = [['REJEITADO', 'Rejeitado']];
    } else { // em-processo
        opcoes = [
            ['AGUARDANDO_PAGAMENTO', 'Aprovado - Aguardando pagamento'],
            ['PAGAMENTO_AGENDADO', 'Solicitação aprovada - Pagamento agendado'],
            ['PAGO_AGUARDANDO_ASSINATURAS', 'Pago - Aguardando assinaturas']
        ];
    }

    // Adicionar opções ao select
    opcoes.forEach(function(opcao) {
        var option = document.createElement('option');
        option.value = opcao[0];
        option.text = opcao[1];
        statusSelect.appendChild(option);
    });

    // Limpar seleção e remover o valor da URL
    statusSelect.value = '';

    // Remover o filtro de status da URL se existir
    var urlParams = new URLSearchParams(window.location.search);
    if (urlParams.has('status')) {
        urlParams.delete('status');
        var newUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '');
        window.history.pushState({}, '', newUrl);
    }
}

// Função para aplicar filtros e determinar a tabela correta
function aplicarFiltrosComTabela(form) {
    // Validar datas antes de aplicar filtros
    var dataInicio = document.getElementById('data_inicio');
    var dataFim = document.getElementById('data_fim');
    var hoje = new Date().toISOString().split('T')[0]; // Formato YYYY-MM-DD

    // Validar que a data de início não seja maior que hoje
    if (dataInicio && dataInicio.value) {
        if (dataInicio.value > hoje) {
            mostrarErroValidacao('A data de início não pode ser maior que hoje.');
            dataInicio.focus();
            return false;
        }
        // Validar que o ano não tenha mais de 4 dígitos
        var anoInicio = dataInicio.value.split('-')[0];
        if (anoInicio && anoInicio.length > 4) {
            mostrarErroValidacao('O ano não pode ter mais de 4 dígitos.');
            dataInicio.focus();
            return false;
        }
    }

    // Validar que a data de fim não seja maior que hoje
    if (dataFim && dataFim.value) {
        if (dataFim.value > hoje) {
            mostrarErroValidacao('A data de fim não pode ser maior que hoje.');
            dataFim.focus();
            return false;
        }
        // Validar que o ano não tenha mais de 4 dígitos
        var anoFim = dataFim.value.split('-')[0];
        if (anoFim && anoFim.length > 4) {
            mostrarErroValidacao('O ano não pode ter mais de 4 dígitos.');
            dataFim.focus();
            return false;
        }
    }

    // Validar que a data de fim não seja menor que a data de início
    if (dataInicio && dataInicio.value && dataFim && dataFim.value) {
        if (dataFim.value < dataInicio.value) {
            mostrarErroValidacao('A data de fim não pode ser menor que a data de início.');
            dataFim.focus();
            return false;
        }
    }

    showLoading('Aplicando filtros...');

    // Obter o status selecionado
    var statusSelect = form.querySelector('#status');
    var statusValue = statusSelect ? statusSelect.value : '';

    // Se o status estiver vazio (Todos), remover o campo do formulário para não enviar na URL
    if (!statusValue || statusValue === '') {
        var statusInput = form.querySelector('input[name="status"]');
        if (statusInput) {
            statusInput.remove();
        }
        // Remover também do select para garantir
        statusSelect.value = '';
    } else {
        // Se houver status selecionado, determinar a tabela correta
        var tabelaId;
        // Mapear status do modelo para tabela
        // CONCLUIDO -> concluidos
        // REJEITADO -> rejeitados
        // Todos os outros -> em-processo
        if (statusValue === 'CONCLUIDO') {
            tabelaId = 'concluidos';
        } else if (statusValue === 'REJEITADO') {
            tabelaId = 'rejeitados';
        } else {
            // AGUARDANDO_PAGAMENTO, PAGAMENTO_AGENDADO,
            // PAGO_AGUARDANDO_ASSINATURAS -> em-processo
            tabelaId = 'em-processo';
        }

        // Atualizar o campo hidden da tabela
        var tabelaAtualInput = form.querySelector('#tabela_atual_input');
        if (tabelaAtualInput) {
            tabelaAtualInput.value = tabelaId;
        }
    }

    // Permitir o submit normal do formulário
    return true;
}

// Função para limpar filtros
function limparFiltros() {
    showLoading('Limpando filtros...');
    var urlParams = new URLSearchParams(window.location.search);
    var tabelaAtual = urlParams.get('tabela_atual');
    var url = window.location.pathname;
    if (tabelaAtual) {
        url += '?tabela_atual=' + tabelaAtual;
    }
    window.location.href = url;
}

// Função para exibir modal de erro
function mostrarErroValidacao(mensagem) {
    var modalErro = document.getElementById('modal-erro-validacao');
    var conteudoErro = document.querySelector('#erro-validacao-content p');
    if (modalErro && conteudoErro) {
        conteudoErro.textContent = mensagem;
        modalErro.classList.add('aberto');
        modalErro.setAttribute('aria-hidden', 'false');
    }
}

// Função para mostrar dados do solicitante
function mostrarDadosSolicitante(pk) {
    var modalDadosSolicitante = document.getElementById('modal-dados-solicitante');
    var dadosSolicitanteContent = document.getElementById('dados-solicitante-content');

    dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
    modalDadosSolicitante.classList.add('aberto');
    modalDadosSolicitante.setAttribute('aria-hidden', 'false');

    // Buscar dados via AJAX
    fetch('/reembolso/' + pk + '/detalhe-gestor/')
        .then(function(r) { return r.json(); })
        .then(function(data) {
            if (data.error) {
                dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">' + escapeHtml(data.error) + '</p>';
                return;
            }

            var solicitante = data.solicitante || {};
            var html = '<div class="detalhe-solicitacao">';
            html += '<div class="detalhe-solicitacao-item"><strong>Nome</strong><span>' + escapeHtml(solicitante.nome || solicitante.email || '—') + '</span></div>';
            html += '<div class="detalhe-solicitacao-item"><strong>E-mail</strong><span>' + escapeHtml(solicitante.email || '—') + '</span></div>';

            // Adicionar dados de pagamento da solicitação específica
            if (data.forma_pagamento) {
                html += '<div style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 2px solid #e1e8ed;">';
                html += '<h4 style="margin: 0 0 1rem; font-size: 1.1rem; font-weight: 700; color: #34495e;">Forma de Pagamento desta Solicitação</h4>';
                if (data.forma_pagamento === 'PIX') {
                    html += '<div class="detalhe-solicitacao-item"><strong>Forma de Pagamento</strong><span>PIX</span></div>';
                    if (data.pix_chave) html += '<div class="detalhe-solicitacao-item"><strong>Chave PIX</strong><span>' + escapeHtml(data.pix_chave) + '</span></div>';
                    if (data.pix_banco) html += '<div class="detalhe-solicitacao-item"><strong>Banco</strong><span>' + escapeHtml(data.pix_banco) + '</span></div>';
                    if (data.pix_cpf) html += '<div class="detalhe-solicitacao-item"><strong>CPF/CNPJ</strong><span>' + escapeHtml(data.pix_cpf) + '</span></div>';
                } else if (data.forma_pagamento === 'TRANSFERENCIA') {
                    html += '<div class="detalhe-solicitacao-item"><strong>Forma de Pagamento</strong><span>Transferência Bancária</span></div>';
                    if (data.transf_banco) {
                        // Mostrar o nome do banco (já está salvo, não precisa verificar se é "Outro")
                        html += '<div class="detalhe-solicitacao-item"><strong>Banco</strong><span>' + escapeHtml(data.transf_banco) + '</span></div>';
                    }
                    // Se for Carteira Digital, mostrar os dados da carteira digital
                    if (data.transf_banco === 'Carteira Digital') {
                        if (data.transf_conta_numero) {
                            html += '<div class="detalhe-solicitacao-item"><strong>Chave (E-mail, CPF ou Telefone)</strong><span>' + escapeHtml(data.transf_conta_numero) + '</span></div>';
                        }
                    } else {
                        // Para banco tradicional, mostrar agência, tipo de conta e número
                        if (data.transf_agencia) html += '<div class="detalhe-solicitacao-item"><strong>Agência</strong><span>' + escapeHtml(data.transf_agencia) + '</span></div>';
                        if (data.transf_conta_tipo) {
                            var tipoConta = data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança';
                            html += '<div class="detalhe-solicitacao-item"><strong>Tipo de Conta</strong><span>' + tipoConta + '</span></div>';
                        }
                        if (data.transf_conta_numero) html += '<div class="detalhe-solicitacao-item"><strong>Conta</strong><span>' + escapeHtml(data.transf_conta_numero) + '</span></div>';
                    }
                    if (data.transf_cpf) html += '<div class="detalhe-solicitacao-item"><strong>CPF/CNPJ</strong><span>' + escapeHtml(data.transf_cpf) + '</span></div>';
                }
                html += '</div>';
            }

            html += '</div>';

            dadosSolicitanteContent.innerHTML = html;
        })
        .catch(function() {
            dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar dados.</p>';
        });
}
