(function() {
    var csrfToken = document.body.dataset.csrf;

    // Configurar data máxima (hoje) para os campos de data
    var hoje = new Date().toISOString().split('T')[0]; // Formato YYYY-MM-DD
    var dataInicioInput = document.getElementById('data_inicio');
    var dataFimInput = document.getElementById('data_fim');

    // Fechar modal de erro
    var btnFecharErro = document.getElementById('modal-erro-validacao-fechar');
    var modalErro = document.getElementById('modal-erro-validacao');
    if (btnFecharErro && modalErro) {
        btnFecharErro.addEventListener('click', function() {
            modalErro.classList.remove('aberto');
            modalErro.setAttribute('aria-hidden', 'true');
        });
        modalErro.addEventListener('click', function(e) {
            if (e.target === modalErro) {
                modalErro.classList.remove('aberto');
                modalErro.setAttribute('aria-hidden', 'true');
            }
        });
    }

    if (dataInicioInput) {
        dataInicioInput.setAttribute('max', hoje);
    }

    if (dataFimInput) {
        dataFimInput.setAttribute('max', hoje);
    }

    // Mostrar primeira tabela por padrão ao carregar a página (se não houver tabela_atual na URL)
    var urlParams = new URLSearchParams(window.location.search);
    var tabelaAtual = urlParams.get('tabela_atual');
    var temFiltros = urlParams.has('data_inicio') || urlParams.has('data_fim') || urlParams.has('status') ||
                     urlParams.has('centro_custo') || urlParams.has('tipo_despesa') || urlParams.has('id');

    if (!tabelaAtual && !temFiltros) {
        // Se não houver tabela_atual na URL e não houver filtros, não mostrar nenhuma tabela
        // Esconder todas as tabelas
        document.querySelectorAll('.tabela-container').forEach(function(tabela) {
            tabela.classList.remove('ativa');
        });
        // Remover classe ativo de todos os botões
        document.querySelectorAll('.btn-tabela').forEach(function(btn) {
            btn.classList.remove('ativo');
        });
        // Esconder formulário de filtros
        var filtersCard = document.getElementById('filters-card');
        if (filtersCard) {
            filtersCard.style.display = 'none';
        }
    } else if (tabelaAtual) {
        mostrarTabela(tabelaAtual, false); // Não recarregar na inicialização
    } else if (temFiltros) {
        // Se houver filtros mas não tabela_atual, mostrar a primeira tabela que tiver dados
        var emProcessoCount = TELA.emProcesso;
        var concluidosCount = TELA.concluidos;
        var rejeitadosCount = TELA.rejeitados;

        if (emProcessoCount > 0) {
            mostrarTabela('em-processo', false); // Não recarregar na inicialização
        } else if (concluidosCount > 0) {
            mostrarTabela('concluidos', false); // Não recarregar na inicialização
        } else if (rejeitadosCount > 0) {
            mostrarTabela('rejeitados', false); // Não recarregar na inicialização
        }
    }

    // Adicionar listeners aos botões
    var btnEmProcesso = document.getElementById('btn-em-processo');
    var btnConcluidos = document.getElementById('btn-concluidos');
    var btnRejeitados = document.getElementById('btn-rejeitados');

    if (btnEmProcesso) {
        btnEmProcesso.addEventListener('click', function() {
            mostrarTabela('em-processo', true); // Recarregar ao clicar
        });
    }
    if (btnConcluidos) {
        btnConcluidos.addEventListener('click', function() {
            mostrarTabela('concluidos', true); // Recarregar ao clicar
        });
    }
    if (btnRejeitados) {
        btnRejeitados.addEventListener('click', function() {
            mostrarTabela('rejeitados', true); // Recarregar ao clicar
        });
    }

    // Modal Ver Solicitação
    var modalVerSolicitacao = document.getElementById('modal-ver-solicitacao');
    var solicitacaoContent = document.getElementById('solicitacao-content');

    // Adicionar listener para botão "Ver Solicitação"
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
                    } else if (data.status_descritivo === 'pagamento_agendado') {
                        statusLabel = 'Pagamento Agendado';
                        statusClass = 'status-pagamento-agendado';
                        statusBg = '#e6f3ff';
                        statusColor = '#3182ce';
                        statusIcon = '📅';
                    }

                    // Se não encontrou nenhum status conhecido, usar o status_descritivo como fallback
                    if (!statusLabel && data.status_descritivo) {
                        statusLabel = data.status_descritivo.replace(/_/g, ' ').replace(/\b\w/g, function(l) { return l.toUpperCase(); });
                        statusClass = 'status-default';
                        statusBg = '#f8f9fa';
                        statusColor = '#34495e';
                        statusIcon = 'ℹ️';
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
                        if ((data.status_descritivo === 'aprovado' || data.status_descritivo === 'aguardando_pagamento' || data.status_descritivo === 'pagamento_agendado') && data.aprovacao_gestor_admin && Object.keys(data.aprovacao_gestor_admin).length > 0) {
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

    document.querySelectorAll('.id-clicavel').forEach(function(link) {
        link.addEventListener('click', function(e) {
            e.preventDefault();
            var pk = this.getAttribute('data-pk');
            solicitacaoContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
            modalVerSolicitacao.classList.add('aberto');
            modalVerSolicitacao.setAttribute('aria-hidden', 'false');

            // Buscar dados completos via AJAX
            fetch('/reembolso/' + pk + '/detalhe-gestor/')
                .then(function(r) { return r.json(); })
                .then(function(data) {
                    if (data.error) {
                        solicitacaoContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">' + escapeHtml(data.error) + '</p>';
                        return;
                    }
                    var html = '<div style="text-align: right; margin-bottom: 1.5rem;">';
                    html += '<a href="/reembolso/' + pk + '/pdf/" class="btn-pdf" target="_blank" rel="noopener" style="padding: 0.5rem 1rem; font-size: 0.95rem;">Visualizar PDF</a>';
                    html += '</div>';

                    html += '<div class="detalhe-solicitacao">';
                    html += '<div class="detalhe-solicitacao-item"><strong>ID da Solicitação</strong><span>#' + pk + '</span></div>';
                    html += '<div class="detalhe-solicitacao-item"><strong>Data</strong><span>' + escapeHtml(data.criado_em || '—') + '</span></div>';
                    html += '<div class="detalhe-solicitacao-item"><strong>Centro de custo</strong><span>' + escapeHtml(data.centro_custo || '—') + '</span></div>';
                    html += '<div class="detalhe-solicitacao-item"><strong>Nome do Gestor</strong><span>' + escapeHtml(data.nome_gestor || '—') + '</span></div>';

                    // Código de despesa
                    html += '<div class="detalhe-solicitacao-item"><strong>Código no orçamento</strong>';
                    if (data.cod_despesa_com_descricao && data.cod_despesa_com_descricao.length > 0) {
                        html += '<span>' + escapeHtml(data.cod_despesa_com_descricao.join(', ')) + '</span>';
                    } else if (data.cod_despesa && data.cod_despesa.length > 0) {
                        html += '<span>' + escapeHtml(data.cod_despesa.join(', ')) + '</span>';
                    } else {
                        html += '<span>—</span>';
                    }
                    html += '</div>';

                    html += '<div class="detalhe-solicitacao-item"><strong>Valor total</strong><span>R$ ' + formatarValor(data.valor_total) + '</span></div>';

                    // Dados de pagamento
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

                    // Itens de despesa agrupados (cada item com seu código, descrição, valor e anexo)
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
                    } else if (data.status_descritivo === 'pagamento_agendado') {
                        statusLabel = 'Pagamento Agendado';
                        statusClass = 'status-pagamento-agendado';
                        statusBg = '#e6f3ff';
                        statusColor = '#3182ce';
                        statusIcon = '📅';
                    }

                    // Se não encontrou nenhum status conhecido, usar o status_descritivo como fallback
                    if (!statusLabel && data.status_descritivo) {
                        statusLabel = data.status_descritivo.replace(/_/g, ' ').replace(/\b\w/g, function(l) { return l.toUpperCase(); });
                        statusClass = 'status-default';
                        statusBg = '#f8f9fa';
                        statusColor = '#34495e';
                        statusIcon = 'ℹ️';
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
                        if ((data.status_descritivo === 'aprovado' || data.status_descritivo === 'aguardando_pagamento' || data.status_descritivo === 'pagamento_agendado') && data.aprovacao_gestor_admin && Object.keys(data.aprovacao_gestor_admin).length > 0) {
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

                    // Mostrar histórico de alterações se houver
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
                    solicitacaoContent.innerHTML = html;

                })
                .catch(function() {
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

    // Listener para solicitantes clicáveis na tabela
    document.querySelectorAll('.solicitante-clicavel').forEach(function(link) {
        link.addEventListener('click', function(e) {
            e.preventDefault();
            var pk = this.getAttribute('data-pk');
            if (pk) mostrarDadosSolicitante(pk);
        });
    });
})();
