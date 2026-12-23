(function() {
    var csrfToken = document.body.dataset.csrf;

    // Modal Ver Solicitação
    var modalVerSolicitacao = document.getElementById('modal-ver-solicitacao');
    var solicitacaoContent = document.getElementById('solicitacao-content');
    document.querySelectorAll('.btn-ver-solicitacao').forEach(function(btn) {
        btn.addEventListener('click', function() {
            var pk = this.getAttribute('data-pk');
            solicitacaoContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
            modalVerSolicitacao.classList.add('aberto');
            modalVerSolicitacao.setAttribute('aria-hidden', 'false');

            // Buscar dados completos via AJAX
            showLoading('Carregando detalhes da solicitação...');
            fetch('/reembolso/' + pk + '/detalhe-gestor/')
                .then(function(r) { return r.json(); })
                .then(function(data) {
                    hideLoading();
                    if (data.error) {
                        solicitacaoContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">' + escapeHtml(data.error) + '</p>';
                        return;
                    }
                    var html = '<div style="text-align: right; margin-bottom: 1.5rem;">';
                    html += '<a href="/reembolso/' + pk + '/pdf/" class="btn-pdf" target="_blank" rel="noopener" style="padding: 0.5rem 1rem; font-size: 0.95rem;">Visualizar PDF</a>';
                    html += '</div>';

                    html += '<div class="detalhe-solicitacao">';
                    // 1. ID da Solicitação
                    html += '<div class="detalhe-solicitacao-item"><strong>ID da Solicitação</strong><span>#' + pk + '</span></div>';
                    // 2. Data
                    html += '<div class="detalhe-solicitacao-item"><strong>Data</strong><span>' + escapeHtml(data.criado_em || '—') + '</span></div>';
                    // 3. Centro de custo
                    html += '<div class="detalhe-solicitacao-item"><strong>Centro de custo</strong><span>' + escapeHtml(data.centro_custo || '—') + '</span></div>';
                    // 3. Itens de despesa agrupados (cada item com seu código, descrição, valor e anexo)
                    html += '<div class="detalhe-solicitacao-item" style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 2px solid #e1e8ed;"><strong>Itens de Despesa</strong>';
                    html += '<div style="margin-top: 1rem;">';
                    if (data.itens && data.itens.length > 0) {
                        data.itens.forEach(function(item, index) {
                            html += '<div style="background: #f8f9fa; border: 1px solid #e1e8ed; border-radius: 8px; padding: 1.25rem; margin-bottom: 1rem;">';
                            html += '<div style="display: flex; align-items: center; margin-bottom: 0.75rem; padding-bottom: 0.75rem; border-bottom: 1px solid #e1e8ed;">';
                            html += '<span style="background: #34495e; color: white; padding: 0.25rem 0.75rem; border-radius: 4px; font-weight: 600; font-size: 0.85rem; margin-right: 0.75rem;">Item ' + (index + 1) + '</span>';
                            html += '<span style="font-weight: 600; color: #34495e;">' + escapeHtml(item.tipo_despesa || '—') + '</span>';
                            html += '<span style="margin-left: auto; font-weight: 700; color: #27ae60; font-size: 1.1rem;">R$ ' + formatarValor(item.valor || 0) + '</span>';
                            html += '</div>';

                            // Código de despesa
                            if (item.cod_despesa_com_descricao || item.cod_despesa) {
                                html += '<div style="margin-bottom: 0.75rem;">';
                                html += '<strong style="color: #7f8c8d; font-size: 0.9rem;">Código no orçamento:</strong> ';
                                html += '<span style="color: #2c3e50;">' + escapeHtml(item.cod_despesa_com_descricao || item.cod_despesa || '—') + '</span>';
                                html += '</div>';
                            }

                            // Data da despesa
                            if (item.data_despesa) {
                                html += '<div style="margin-bottom: 0.75rem;">';
                                html += '<strong style="color: #7f8c8d; font-size: 0.9rem;">Data da despesa:</strong> ';
                                html += '<span style="color: #2c3e50;">' + escapeHtml(item.data_despesa) + '</span>';
                                html += '</div>';
                            }

                            // Descrição
                            if (item.descricao) {
                                html += '<div style="margin-bottom: 0.75rem; width: 100%; min-width: 0; box-sizing: border-box;">';
                                html += '<strong style="color: #7f8c8d; font-size: 0.9rem; display: block; margin-bottom: 0.25rem;">Descrição:</strong> ';
                                html += '<span style="color: #2c3e50; display: block; width: 100%; box-sizing: border-box; word-wrap: break-word; word-break: break-word; white-space: pre-wrap; overflow-wrap: anywhere; max-width: 100%;">' + escapeHtml(item.descricao) + '</span>';
                                html += '</div>';
                            }

                            // Anexo
                            if (item.anexo_url) {
                                html += '<div style="margin-top: 0.75rem; padding-top: 0.75rem; border-top: 1px solid #e1e8ed;">';
                                html += '<strong style="color: #7f8c8d; font-size: 0.9rem;">📎 Anexo:</strong> ';
                                html += '<a href="' + escapeHtml(item.anexo_url) + '" target="_blank" rel="noopener" style="color: #3498db; text-decoration: none; font-weight: 600;">';
                                html += escapeHtml(item.anexo_nome || 'Visualizar anexo');
                                html += '</a>';
                                html += '</div>';
                            }

                            html += '</div>';
                        });
                    } else {
                        html += '<span>—</span>';
                    }
                    html += '</div></div>';
                    // 4. Valor total
                    html += '<div class="detalhe-solicitacao-item"><strong>Valor total</strong><span>R$ ' + formatarValor(data.valor_total) + '</span></div>';
                    // 7. Nome do Gestor
                    html += '<div class="detalhe-solicitacao-item"><strong>Nome do Gestor</strong><span>' + escapeHtml(data.nome_gestor || '—') + '</span></div>';
                    // 8. Forma de Pagamento
                    if (data.forma_pagamento) {
                        html += '<div class="detalhe-solicitacao-item"><strong>Forma de Pagamento</strong>';
                        if (data.forma_pagamento === 'PIX') {
                            html += '<div style="margin-top: 0.5rem;">';
                            html += '<span style="display: block; margin-bottom: 0.5rem;"><strong>PIX</strong></span>';
                            if (data.pix_chave) html += '<span style="display: block; margin-bottom: 0.25rem;">Chave PIX: ' + escapeHtml(data.pix_chave) + '</span>';
                            if (data.pix_banco) html += '<span style="display: block; margin-bottom: 0.25rem;">Banco: ' + escapeHtml(data.pix_banco) + '</span>';
                            if (data.pix_cpf) html += '<span style="display: block;">CPF/CNPJ: ' + escapeHtml(data.pix_cpf) + '</span>';
                            html += '</div>';
                        } else if (data.forma_pagamento === 'TRANSFERENCIA') {
                            html += '<div style="margin-top: 0.5rem;">';
                            html += '<span style="display: block; margin-bottom: 0.5rem;"><strong>Transferência Bancária</strong></span>';
                            if (data.transf_banco) html += '<span style="display: block; margin-bottom: 0.25rem;">Banco: ' + escapeHtml(data.transf_banco) + '</span>';
                            if (data.transf_agencia) html += '<span style="display: block; margin-bottom: 0.25rem;">Agência: ' + escapeHtml(data.transf_agencia) + '</span>';
                            if (data.transf_conta_tipo) {
                                var tipoConta = data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança';
                                html += '<span style="display: block; margin-bottom: 0.25rem;">Tipo de Conta: ' + tipoConta + '</span>';
                            }
                            if (data.transf_conta_numero) html += '<span style="display: block;">Conta: ' + escapeHtml(data.transf_conta_numero) + '</span>';
                            if (data.transf_cpf) html += '<span style="display: block;">CPF/CNPJ: ' + escapeHtml(data.transf_cpf) + '</span>';
                            html += '</div>';
                        }
                        html += '</div>';
                    }
                    // 9. Status da Solicitação
                    html += '<div style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 2px solid #e1e8ed;" id="status-section">';
                    html += '<h3 style="color: #34495e; font-size: 1.1rem; font-weight: 700; margin-bottom: 1rem;">Status da Solicitação</h3>';

                    var statusLabel = '';
                    var statusClass = '';
                    var statusBg = '';
                    var statusColor = '';
                    var statusIcon = '';

                    if (data.status_descritivo === 'aguardando_gestor') {
                        statusLabel = 'Aguardando aprovação de gestor';
                        statusClass = 'status-aguardando-gestor';
                        statusBg = '#fef3c7';
                        statusColor = '#d69e2e';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'aguardando_gestor_admin') {
                        statusLabel = 'Aguardando aprovação de gestor administrativo';
                        statusClass = 'status-aguardando-gestor-admin';
                        statusBg = '#bee3f8';
                        statusColor = '#3182ce';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'aprovado' || data.status_descritivo === 'aguardando_pagamento') {
                        statusLabel = 'Aprovado';
                        statusClass = 'status-aprovado';
                        statusBg = '#c6f6d5';
                        statusColor = '#38a169';
                        statusIcon = '✓';
                    } else if (data.status_descritivo === 'rejeitado' || data.status_descritivo === 'rejeitado_gestor' || data.status_descritivo === 'rejeitado_gestor_admin') {
                        statusLabel = 'Rejeitado';
                        statusClass = 'status-rejeitado';
                        statusBg = '#fed7d7';
                        statusColor = '#e53e3e';
                        statusIcon = '✗';
                    } else if (data.status_descritivo === 'pago_aguardando_assinaturas') {
                        statusLabel = 'Pago - Aguardando assinaturas';
                        statusClass = 'status-pago-aguardando';
                        statusBg = '#e6f3ff';
                        statusColor = '#3182ce';
                        statusIcon = '📝';
                    } else if (data.status_descritivo === 'concluido') {
                        statusLabel = 'Concluído';
                        statusClass = 'status-concluido';
                        statusBg = '#d5f4e6';
                        statusColor = '#1e8449';
                        statusIcon = '✓';
                    }

                    if (statusLabel) {
                        html += '<div style="background: ' + statusBg + '; border-left: 4px solid ' + statusColor + '; padding: 1rem 1.25rem; border-radius: 6px; margin-bottom: 1rem;">';
                        html += '<div style="display: flex; align-items: center; gap: 0.5rem; margin-bottom: 0.75rem;">';
                        html += '<span style="font-size: 1.5rem;">' + statusIcon + '</span>';
                        html += '<strong style="color: ' + statusColor + '; font-size: 1.1rem;">' + escapeHtml(statusLabel) + '</strong>';
                        html += '</div>';

                        // Adicionar informações de assinatura DocuSign se aguardando assinatura
                        if (data.status_descritivo === 'pago_aguardando_assinaturas' && data.status_docusign && data.status_docusign.aguardando_assinatura && data.status_docusign.aguardando_assinatura.length > 0) {
                            var nomesAguardando = data.status_docusign.aguardando_assinatura.map(function(s) { return s.nome; }).join(', ');
                            html += '<div style="margin-top: 0.75rem; padding-top: 0.75rem; border-top: 1px solid rgba(0,0,0,0.1);"><small style="color: #856404;">Aguardando assinatura de: ' + escapeHtml(nomesAguardando) + '</small></div>';
                        }

                        // Se aprovado, mostrar informações de aprovação
                        if ((data.status_descritivo === 'aprovado' || data.status_descritivo === 'aguardando_pagamento') && data.aprovacao_gestor_admin && Object.keys(data.aprovacao_gestor_admin).length > 0) {
                            if (data.aprovacao_gestor_admin.aprovado_por_nome || data.aprovacao_gestor_admin.aprovado_por_email) {
                                html += '<p style="margin: 0.5rem 0 0; color: ' + statusColor + '; font-size: 0.95rem;">';
                                html += '<strong>Aprovado por:</strong> ';
                                if (data.aprovacao_gestor_admin.aprovado_por_nome) {
                                    html += escapeHtml(data.aprovacao_gestor_admin.aprovado_por_nome);
                                    if (data.aprovacao_gestor_admin.aprovado_por_email) {
                                        html += ' (' + escapeHtml(data.aprovacao_gestor_admin.aprovado_por_email) + ')';
                                    }
                                } else {
                                    html += escapeHtml(data.aprovacao_gestor_admin.aprovado_por_email);
                                }
                                html += '</p>';
                            }
                            if (data.aprovacao_gestor_admin.aprovado_em) {
                                html += '<p style="margin: 0.5rem 0 0; color: ' + statusColor + '; font-size: 0.95rem;">';
                                html += '<strong>Data:</strong> ' + escapeHtml(data.aprovacao_gestor_admin.aprovado_em);
                                html += '</p>';
                            }
                        }

                        // Se rejeitado, mostrar motivo
                        if ((data.status_descritivo === 'rejeitado' || data.status_descritivo === 'rejeitado_gestor' || data.status_descritivo === 'rejeitado_gestor_admin') && data.motivo_rejeicao) {
                            html += '<div style="margin-top: 1rem; padding-top: 1rem; border-top: 1px solid ' + statusColor + ';">';
                            html += '<p style="margin: 0 0 0.5rem; color: ' + statusColor + '; font-size: 0.95rem; font-weight: 600;">Motivo da Rejeição:</p>';
                            html += '<p style="margin: 0; color: ' + statusColor + '; font-size: 0.95rem; line-height: 1.6; white-space: pre-wrap;">' + escapeHtml(data.motivo_rejeicao) + '</p>';
                            html += '</div>';
                        }

                        html += '</div>';
                    }

                    // Fechar div de status
                    html += '</div>';

                    // Mostrar histórico de alterações se houver (sempre que houver histórico, não apenas quando rejeitada)
                    if (data.historico && data.historico.length > 0) {
                        html += '<div style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 2px solid #e1e8ed;">';
                        html += '<h3 style="margin: 0 0 1rem; color: #2c3e50; font-size: 1.1rem; font-weight: 600;">Histórico de Alterações</h3>';
                        html += '<div style="background: #f8f9fa; border-radius: 6px; padding: 1rem;">';
                        data.historico.forEach(function(hist) {
                            html += '<div style="margin-bottom: 1rem; padding-bottom: 1rem; border-bottom: 1px solid #e1e8ed;">';
                            html += '<div style="display: flex; justify-content: space-between; align-items: start; margin-bottom: 0.5rem;">';
                            html += '<strong style="color: #34495e; font-size: 0.95rem;">' + escapeHtml(hist.acao) + '</strong>';
                            html += '<span style="color: #7f8c8d; font-size: 0.85rem;">' + escapeHtml(hist.data) + '</span>';
                            html += '</div>';
                            if (hist.descricao) {
                                var descricao = hist.descricao || '';
                                // Se contém "Alterações realizadas:", separar cada alteração por linha
                                if (descricao.indexOf('Alterações realizadas:') !== -1) {
                                    var partes = descricao.split('Alterações realizadas:');
                                    var textoAntes = escapeHtml(partes[0]);
                                    var alteracoes = partes[1] || '';

                                    html += '<p style="margin: 0.25rem 0; color: #2c3e50; font-size: 0.9rem; line-height: 1.5;">' + textoAntes + '</p>';

                                    if (alteracoes) {
                                        // Separar por ponto e vírgula e criar uma lista
                                        var listaAlteracoes = alteracoes.split(';').map(function(a) { return a.trim(); }).filter(function(a) { return a.length > 0; });
                                        if (listaAlteracoes.length > 0) {
                                            html += '<div style="margin: 0.5rem 0; padding-left: 1rem;">';
                                            html += '<strong style="color: #34495e; font-size: 0.9rem;">Alterações realizadas:</strong>';
                                            html += '<ul style="margin: 0.5rem 0 0; padding-left: 1.5rem; color: #2c3e50; font-size: 0.9rem; line-height: 1.8;">';
                                            listaAlteracoes.forEach(function(alt) {
                                                html += '<li style="margin-bottom: 0.25rem;">' + escapeHtml(alt) + '</li>';
                                            });
                                            html += '</ul>';
                                            html += '</div>';
                                        }
                                    }
                                } else {
                                    html += '<p style="margin: 0.25rem 0; color: #2c3e50; font-size: 0.9rem; line-height: 1.5;">' + escapeHtml(descricao) + '</p>';
                                }
                            }
                            html += '<p style="margin: 0.25rem 0 0; color: #7f8c8d; font-size: 0.85rem;">Por: ' + escapeHtml(hist.usuario) + '</p>';
                            html += '</div>';
                        });
                        html += '</div>';
                        html += '</div>';
                    }

                    html += '</div>';
                    html += '</div>';

                    solicitacaoContent.innerHTML = html;

                })
                .catch(function() {
                    hideLoading();
                    solicitacaoContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar dados.</p>';
                });
        });
    });
    var btnFecharVerSolicitacao = document.getElementById('modal-ver-solicitacao-fechar');
    if (btnFecharVerSolicitacao) {
        btnFecharVerSolicitacao.addEventListener('click', function() {
            modalVerSolicitacao.classList.remove('aberto');
            modalVerSolicitacao.setAttribute('aria-hidden', 'true');
        });
    }
    modalVerSolicitacao.addEventListener('click', function(e) {
        if (e.target === modalVerSolicitacao) {
            modalVerSolicitacao.classList.remove('aberto');
            modalVerSolicitacao.setAttribute('aria-hidden', 'true');
        }
    });

    // Função para mostrar dados do solicitante
    function mostrarDadosSolicitante(pk) {
        var modalDadosSolicitante = document.getElementById('modal-dados-solicitante');
        var dadosSolicitanteContent = document.getElementById('dados-solicitante-content');

        dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
        modalDadosSolicitante.classList.add('aberto');
        modalDadosSolicitante.setAttribute('aria-hidden', 'false');

        // Buscar dados via AJAX
        showLoading('Carregando dados do solicitante...');
        fetch('/reembolso/' + pk + '/detalhe-gestor/')
            .then(function(r) { return r.json(); })
            .then(function(data) {
                hideLoading();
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
                hideLoading();
                dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar dados.</p>';
            });
    }

    // Modal Dados do Solicitante
    var modalDadosSolicitante = document.getElementById('modal-dados-solicitante');
    var btnFecharDadosSolicitante = document.getElementById('modal-dados-solicitante-fechar');
    if (btnFecharDadosSolicitante) {
        btnFecharDadosSolicitante.addEventListener('click', function() {
            modalDadosSolicitante.classList.remove('aberto');
            modalDadosSolicitante.setAttribute('aria-hidden', 'true');
        });
    }
    modalDadosSolicitante.addEventListener('click', function(e) {
        if (e.target === modalDadosSolicitante) {
            modalDadosSolicitante.classList.remove('aberto');
            modalDadosSolicitante.setAttribute('aria-hidden', 'true');
        }
    });

    // Listener para e-mails clicáveis na tabela
    document.querySelectorAll('.email-clicavel').forEach(function(email) {
        email.addEventListener('click', function(e) {
            e.preventDefault();
            var pk = this.getAttribute('data-pk');
            if (pk) mostrarDadosSolicitante(pk);
        });
        email.addEventListener('mouseenter', function() {
            this.style.color = '#2c3e50';
            this.style.textDecoration = 'underline';
        });
        email.addEventListener('mouseleave', function() {
            this.style.color = '#34495e';
            this.style.textDecoration = 'none';
        });
    });

    // ---- Seleção / lote / ações individuais ----
    var isGestorAdmin = TELA.financeiro;
    var totalAprovaveis = TELA.totalAprovaveis;

    var modalRejeitar = document.getElementById('modal-rejeitar');
    var formRejeitar = document.getElementById('form-rejeitar');
    var modalRejeitarLote = document.getElementById('modal-rejeitar-lote');
    var formRejeitarLote = document.getElementById('form-rejeitar-lote');
    var rejeitarLoteIdsCsv = document.getElementById('rejeitar-lote-ids-csv');
    var rejeitarLoteMotivos = document.getElementById('rejeitar-lote-motivos');

    var modalEscolhaLote = document.getElementById('modal-escolha-lote');
    var escolhaTitulo = document.getElementById('escolha-lote-titulo');
    var escolhaTexto = document.getElementById('escolha-lote-texto');
    var btnEscolhaSelecionados = document.getElementById('btn-escolha-selecionados');
    var btnEscolhaUnico = document.getElementById('btn-escolha-unico');
    var btnEscolhaCancelar = document.getElementById('btn-escolha-cancelar');
    var escolhaPendente = null;

    var modalProgramarPagamento = document.getElementById('modal-programar-pagamento');
    var formProgramarPagamento = document.getElementById('form-programar-pagamento');
    var btnCancelarProgramar = document.getElementById('btn-cancelar-programar');
    var btnFecharProgramar = document.getElementById('modal-programar-pagamento-fechar');
    var checkMarcarComoPago = document.getElementById('marcar_como_pago');
    var inputDataPagamento = document.getElementById('data_pagamento');
    var modalAprovarTodos = document.getElementById('modal-aprovar-todos');
    var modalIdsCsv = document.getElementById('modal-ids-csv');

    var checkTodosPagina = document.getElementById('check-todos-pagina');
    var formAprovarLote = document.getElementById('form-aprovar-lote');
    var loteIdsCsv = document.getElementById('lote-ids-csv');
    var loteAprovarTodos = document.getElementById('lote-aprovar-todos');
    var loteAcao = document.getElementById('lote-acao');
    var btnAprovarSelecionados = document.getElementById('btn-aprovar-selecionados');
    var btnRejeitarSelecionados = document.getElementById('btn-rejeitar-selecionados');
    var btnLimparSelecao = document.getElementById('btn-limpar-selecao');
    var btnSelecionarTodos = document.getElementById('btn-selecionar-todos');
    var bulkBar = document.getElementById('aprovacao-lote-bar');
    var loteTexto = document.getElementById('lote-texto');

    function getChecksPagina() {
        return Array.prototype.slice.call(document.querySelectorAll('.check-item'));
    }

    function getSelectedIds() {
        var ids = [];
        var seen = {};
        getChecksPagina().forEach(function(cb) {
            if (cb.checked && !seen[cb.value]) {
                seen[cb.value] = true;
                ids.push(cb.value);
            }
        });
        return ids;
    }

    function getLabelForId(id) {
        var cb = document.querySelector('.check-item[value="' + id + '"]');
        return (cb && cb.getAttribute('data-label')) || ('#' + id);
    }

    function syncChecksByValue(value, checked) {
        getChecksPagina().forEach(function(cb) {
            if (cb.value === value) cb.checked = checked;
        });
        document.querySelectorAll('tr[data-pk="' + value + '"], .reembolso-card-mobile[data-pk="' + value + '"]').forEach(function(el) {
            if (checked) el.classList.add('selecionada');
            else el.classList.remove('selecionada');
        });
    }

    function updateBulkUI() {
        var ids = getSelectedIds();
        var checks = getChecksPagina();
        var temSelecao = ids.length > 0;

        if (bulkBar) {
            if (temSelecao) bulkBar.classList.add('com-selecao');
            else bulkBar.classList.remove('com-selecao');
            var todasMarcadas = checks.length > 0 && checks.every(function(cb) { return cb.checked; });
            if (todasMarcadas) bulkBar.classList.add('com-selecao-completa');
            else bulkBar.classList.remove('com-selecao-completa');
        }

        if (loteTexto) {
            if (temSelecao) {
                var label = ids.length === 1 ? '1 selecionada' : ids.length + ' selecionadas';
                loteTexto.innerHTML = '<span class="count-selecionadas">' + escapeHtml(label) + '</span> · ' + totalAprovaveis + ' pendente' + (totalAprovaveis !== 1 ? 's' : '');
            } else {
                loteTexto.innerHTML = '<span class="hint-selecao">Marque as solicitações para aprovar ou rejeitar em lote · ' + totalAprovaveis + ' pendente' + (totalAprovaveis !== 1 ? 's' : '') + '</span>';
            }
        }

        if (btnAprovarSelecionados) {
            btnAprovarSelecionados.textContent = temSelecao
                ? ('Aprovar selecionados (' + ids.length + ')')
                : 'Aprovar selecionados';
        }
        if (btnRejeitarSelecionados) {
            btnRejeitarSelecionados.textContent = temSelecao
                ? ('Rejeitar selecionados (' + ids.length + ')')
                : 'Rejeitar selecionados';
        }

        if (checkTodosPagina && checks.length) {
            var allChecked = checks.every(function(cb) { return cb.checked; });
            var someChecked = checks.some(function(cb) { return cb.checked; });
            checkTodosPagina.checked = allChecked;
            checkTodosPagina.indeterminate = someChecked && !allChecked;
        }
    }

    function abrirModal(el) {
        if (!el) return;
        el.classList.add('aberto');
        el.setAttribute('aria-hidden', 'false');
    }

    function fecharModal(el) {
        if (!el) return;
        el.classList.remove('aberto');
        el.setAttribute('aria-hidden', 'true');
    }

    function abrirModalProgramar(pk, loteOpts) {
        loteOpts = loteOpts || null;
        if (loteOpts) {
            formProgramarPagamento.action = TELA.urlLote;
            if (modalAprovarTodos) modalAprovarTodos.value = loteOpts.aprovarTodos ? '1' : '0';
            if (modalIdsCsv) modalIdsCsv.value = loteOpts.idsCsv || '';
            var titulo = modalProgramarPagamento.querySelector('.modal-header h2 span:last-child');
            if (titulo) {
                titulo.textContent = loteOpts.aprovarTodos ? 'Aprovar todos' : 'Aprovar selecionados';
            }
        } else {
            formProgramarPagamento.action = '/reembolso/' + pk + '/programar-pagamento/';
            if (modalAprovarTodos) modalAprovarTodos.value = '0';
            if (modalIdsCsv) modalIdsCsv.value = '';
            var tituloPadrao = modalProgramarPagamento.querySelector('.modal-header h2 span:last-child');
            if (tituloPadrao) tituloPadrao.textContent = 'Programar Pagamento';
        }
        inputDataPagamento.value = '';
        checkMarcarComoPago.checked = false;
        var hoverOverlay = document.getElementById('hover-overlay');
        if (hoverOverlay) hoverOverlay.style.opacity = '0';
        abrirModal(modalProgramarPagamento);
    }

    function abrirRejeitarIndividual(pk) {
        formRejeitar.action = '/reembolso/' + pk + '/decidir/';
        document.getElementById('rejeitar-pk').value = pk;
        document.getElementById('motivo_rejeicao').value = '';
        abrirModal(modalRejeitar);
    }

    function abrirRejeitarLote(ids) {
        if (!ids || !ids.length) {
            alert('Selecione ao menos uma solicitação.');
            return;
        }
        if (rejeitarLoteIdsCsv) rejeitarLoteIdsCsv.value = ids.join(',');
        var html = '<p style="color:#718096;margin:0 0 1rem;font-size:0.9rem;">Informe o motivo da rejeição para cada solicitação.</p>';
        ids.forEach(function(id) {
            html += '<div class="motivo-lote-item">';
            html += '<strong>' + escapeHtml(getLabelForId(id)) + '</strong>';
            html += '<textarea name="motivo_' + id + '" rows="3" required placeholder="Motivo da rejeição..."></textarea>';
            html += '</div>';
        });
        if (rejeitarLoteMotivos) rejeitarLoteMotivos.innerHTML = html;
        abrirModal(modalRejeitarLote);
    }

    function aprovarIndividual(pk) {
        if (isGestorAdmin) {
            abrirModalProgramar(pk, null);
            return;
        }
        var form = document.querySelector('.form-aprovar-individual[data-pk="' + pk + '"]');
        if (form) {
            showLoading('Aprovando solicitação...');
            form.submit();
        }
    }

    function enviarAprovacaoLote(aprovarTodos) {
        var ids = getSelectedIds();
        if (aprovarTodos) {
            if (!totalAprovaveis) {
                alert('Não há solicitações pendentes para aprovar.');
                return;
            }
        } else {
            if (!ids.length) {
                alert('Selecione ao menos uma solicitação.');
                return;
            }
        }

        if (isGestorAdmin) {
            abrirModalProgramar(null, {
                aprovarTodos: !!aprovarTodos,
                idsCsv: aprovarTodos ? '' : ids.join(',')
            });
            return;
        }
        if (!formAprovarLote) return;
        if (loteAcao) loteAcao.value = 'aprovar';
        if (loteAprovarTodos) loteAprovarTodos.value = aprovarTodos ? '1' : '0';
        if (loteIdsCsv) loteIdsCsv.value = aprovarTodos ? '' : ids.join(',');
        showLoading(aprovarTodos ? 'Aprovando todas as solicitações...' : 'Aprovando solicitações selecionadas...');
        formAprovarLote.submit();
    }

    function fecharEscolhaLote() {
        escolhaPendente = null;
        fecharModal(modalEscolhaLote);
    }

    function perguntarEscopoAcao(acao, pk) {
        var ids = getSelectedIds();
        if (ids.length <= 1) {
            if (acao === 'aprovar') aprovarIndividual(pk);
            else abrirRejeitarIndividual(pk);
            return;
        }

        escolhaPendente = { acao: acao, pk: String(pk), ids: ids };
        if (escolhaTitulo) escolhaTitulo.textContent = acao === 'aprovar' ? 'Aprovar' : 'Rejeitar';
        if (escolhaTexto) {
            escolhaTexto.textContent = 'Há ' + ids.length + ' solicitações selecionadas. O que deseja fazer?';
        }
        if (btnEscolhaSelecionados) {
            btnEscolhaSelecionados.className = 'btn-escolha-selecionados' + (acao === 'rejeitar' ? ' rejeitar' : '');
            btnEscolhaSelecionados.textContent = acao === 'aprovar'
                ? ('Aprovar as ' + ids.length + ' selecionadas')
                : ('Rejeitar as ' + ids.length + ' selecionadas');
        }
        if (btnEscolhaUnico) {
            btnEscolhaUnico.textContent = acao === 'aprovar'
                ? ('Aprovar apenas a #' + pk)
                : ('Rejeitar apenas a #' + pk);
        }
        abrirModal(modalEscolhaLote);
    }

    // Checkbox listeners
    getChecksPagina().forEach(function(cb) {
        cb.addEventListener('change', function() {
            syncChecksByValue(this.value, this.checked);
            updateBulkUI();
        });
    });

    if (checkTodosPagina) {
        checkTodosPagina.addEventListener('change', function() {
            var checked = this.checked;
            getChecksPagina().forEach(function(cb) {
                cb.checked = checked;
                syncChecksByValue(cb.value, checked);
            });
            updateBulkUI();
        });
    }

    if (btnLimparSelecao) {
        btnLimparSelecao.addEventListener('click', function() {
            getChecksPagina().forEach(function(cb) {
                cb.checked = false;
                syncChecksByValue(cb.value, false);
            });
            updateBulkUI();
        });
    }

    if (btnAprovarSelecionados) {
        btnAprovarSelecionados.addEventListener('click', function() {
            enviarAprovacaoLote(false);
        });
    }

    if (btnSelecionarTodos) {
        btnSelecionarTodos.addEventListener('click', function() {
            getChecksPagina().forEach(function(cb) {
                cb.checked = true;
                syncChecksByValue(cb.value, true);
            });
            updateBulkUI();
        });
    }

    if (btnRejeitarSelecionados) {
        btnRejeitarSelecionados.addEventListener('click', function() {
            var ids = getSelectedIds();
            if (!ids.length) {
                alert('Selecione ao menos uma solicitação.');
                return;
            }
            abrirRejeitarLote(ids);
        });
    }

    // Aprovar individual (gestor admin = programar; gestor = form)
    document.querySelectorAll('.btn-programar-pagamento').forEach(function(btn) {
        btn.addEventListener('click', function(e) {
            var pk = this.getAttribute('data-pk');
            // Botão "Aprovar" do gestor admin (tem btn-aprovar-manual)
            if (this.classList.contains('btn-aprovar-manual')) {
                e.preventDefault();
                perguntarEscopoAcao('aprovar', pk);
                return;
            }
            // Programar pagamento (já aprovado)
            abrirModalProgramar(pk, null);
        });
    });

    document.querySelectorAll('.form-aprovar-individual').forEach(function(form) {
        form.addEventListener('submit', function(e) {
            e.preventDefault();
            var pk = this.getAttribute('data-pk');
            perguntarEscopoAcao('aprovar', pk);
        });
    });

    document.querySelectorAll('.btn-rejeitar-manual').forEach(function(btn) {
        btn.addEventListener('click', function() {
            perguntarEscopoAcao('rejeitar', this.getAttribute('data-pk'));
        });
    });

    if (btnEscolhaSelecionados) {
        btnEscolhaSelecionados.addEventListener('click', function() {
            if (!escolhaPendente) return;
            var acao = escolhaPendente.acao;
            var ids = escolhaPendente.ids.slice();
            fecharEscolhaLote();
            if (acao === 'aprovar') enviarAprovacaoLote(false);
            else abrirRejeitarLote(ids);
        });
    }

    if (btnEscolhaUnico) {
        btnEscolhaUnico.addEventListener('click', function() {
            if (!escolhaPendente) return;
            var acao = escolhaPendente.acao;
            var pk = escolhaPendente.pk;
            fecharEscolhaLote();
            if (acao === 'aprovar') aprovarIndividual(pk);
            else abrirRejeitarIndividual(pk);
        });
    }

    if (btnEscolhaCancelar) {
        btnEscolhaCancelar.addEventListener('click', fecharEscolhaLote);
    }
    var btnFecharEscolha = document.getElementById('modal-escolha-lote-fechar');
    if (btnFecharEscolha) btnFecharEscolha.addEventListener('click', fecharEscolhaLote);
    if (modalEscolhaLote) {
        modalEscolhaLote.addEventListener('click', function(e) {
            if (e.target === modalEscolhaLote) fecharEscolhaLote();
        });
    }

    // Modal rejeitar individual
    var btnFecharRejeitar = document.getElementById('modal-rejeitar-fechar');
    if (btnFecharRejeitar) {
        btnFecharRejeitar.addEventListener('click', function() { fecharModal(modalRejeitar); });
    }
    if (modalRejeitar) {
        modalRejeitar.addEventListener('click', function(e) {
            if (e.target === modalRejeitar) fecharModal(modalRejeitar);
        });
    }

    // Modal rejeitar lote
    var btnFecharRejeitarLote = document.getElementById('modal-rejeitar-lote-fechar');
    if (btnFecharRejeitarLote) {
        btnFecharRejeitarLote.addEventListener('click', function() { fecharModal(modalRejeitarLote); });
    }
    if (modalRejeitarLote) {
        modalRejeitarLote.addEventListener('click', function(e) {
            if (e.target === modalRejeitarLote) fecharModal(modalRejeitarLote);
        });
    }
    if (formRejeitarLote) {
        formRejeitarLote.addEventListener('submit', function(e) {
            var areas = formRejeitarLote.querySelectorAll('textarea[required]');
            for (var i = 0; i < areas.length; i++) {
                if (!(areas[i].value || '').trim()) {
                    e.preventDefault();
                    alert('Informe o motivo da rejeição para todas as solicitações.');
                    areas[i].focus();
                    return false;
                }
            }
            showLoading('Rejeitando solicitações...');
        });
    }

    // Modal programar pagamento
    var labelMarcarPago = document.getElementById('label-marcar-pago');
    var hoverOverlay = document.getElementById('hover-overlay');
    if (labelMarcarPago && hoverOverlay) {
        labelMarcarPago.addEventListener('mouseenter', function() {
            this.style.borderColor = '#3182ce';
            this.style.boxShadow = '0 4px 12px rgba(49, 130, 206, 0.15)';
            hoverOverlay.style.opacity = '1';
        });
        labelMarcarPago.addEventListener('mouseleave', function() {
            this.style.borderColor = '#e1e8ed';
            this.style.boxShadow = 'none';
            hoverOverlay.style.opacity = '0';
        });
    }

    function fecharModalProgramar() { fecharModal(modalProgramarPagamento); }
    if (btnCancelarProgramar) btnCancelarProgramar.addEventListener('click', fecharModalProgramar);
    if (btnFecharProgramar) btnFecharProgramar.addEventListener('click', fecharModalProgramar);
    if (modalProgramarPagamento) {
        modalProgramarPagamento.addEventListener('click', function(e) {
            if (e.target === modalProgramarPagamento) fecharModalProgramar();
        });
    }
    if (formProgramarPagamento) {
        formProgramarPagamento.addEventListener('submit', function(e) {
            if (!checkMarcarComoPago.checked && !inputDataPagamento.value) {
                e.preventDefault();
                alert('Por favor, informe uma data de pagamento ou marque como pago imediatamente.');
                return false;
            }
            if (formProgramarPagamento.action.indexOf('decidir-lote') !== -1) {
                showLoading('Aprovando solicitações...');
            }
        });
    }

    updateBulkUI();
})();
