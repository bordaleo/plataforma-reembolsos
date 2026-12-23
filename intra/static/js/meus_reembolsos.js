(function() {
    var modal = document.getElementById('modal-ver-reembolso');
    var btnFechar = document.getElementById('modal-reembolso-fechar');
    var titulo = document.getElementById('modal-reembolso-titulo');
    var detalheId = document.getElementById('detalhe-id');
    var detalheData = document.getElementById('detalhe-data');
    var detalheCentro = document.getElementById('detalhe-centro');
    var detalheCod = document.getElementById('detalhe-cod');
    var tbodyItens = document.getElementById('detalhe-itens');
    var detalheTotal = document.getElementById('detalhe-total');

    function abrirModal() { modal.classList.add('aberto'); modal.setAttribute('aria-hidden', 'false'); }
    function fecharModal() { modal.classList.remove('aberto'); modal.setAttribute('aria-hidden', 'true'); }

    document.querySelectorAll('.btn-ver').forEach(function(btn) {
        btn.addEventListener('click', function() {
            var pk = this.getAttribute('data-pk');
            showLoading('Carregando detalhes da solicitação...');
            fetch('/reembolso/' + pk + '/detalhe/')
                .then(function(r) { return r.json(); })
                .then(function(data) {
                    hideLoading();
                    if (data.error) return;
                    titulo.textContent = 'Solicitação de Reembolso #' + pk + ' - ' + data.criado_em;
                    detalheId.textContent = '#' + pk;
                    detalheData.textContent = data.criado_em;
                    detalheCentro.textContent = data.centro_custo;
                    detalheCod.textContent = data.cod_despesa;

                    // Exibir itens agrupados
                    var itensContainer = document.getElementById('detalhe-itens-container');
                    itensContainer.innerHTML = '';
                    if (data.itens && data.itens.length > 0) {
                        data.itens.forEach(function(item, index) {
                            var itemDiv = document.createElement('div');
                            itemDiv.style.cssText = 'background: #f8f9fa; border: 1px solid #e1e8ed; border-radius: 8px; padding: 1.25rem; margin-bottom: 1rem; min-width: 0; max-width: 100%; box-sizing: border-box;';

                            var headerDiv = document.createElement('div');
                            headerDiv.style.cssText = 'display: flex; align-items: center; margin-bottom: 0.75rem; padding-bottom: 0.75rem; border-bottom: 1px solid #e1e8ed;';

                            var badge = document.createElement('span');
                            badge.style.cssText = 'background: #34495e; color: white; padding: 0.25rem 0.75rem; border-radius: 4px; font-weight: 600; font-size: 0.85rem; margin-right: 0.75rem;';
                            badge.textContent = 'Item ' + (index + 1);
                            headerDiv.appendChild(badge);

                            var tipoSpan = document.createElement('span');
                            tipoSpan.style.cssText = 'font-weight: 600; color: #34495e;';
                            tipoSpan.textContent = item.tipo_despesa || '—';
                            headerDiv.appendChild(tipoSpan);

                            var valorSpan = document.createElement('span');
                            valorSpan.style.cssText = 'margin-left: auto; font-weight: 700; color: #27ae60; font-size: 1.1rem;';
                            valorSpan.textContent = 'R$ ' + formatarValor(item.valor || 0);
                            headerDiv.appendChild(valorSpan);

                            itemDiv.appendChild(headerDiv);

                            // Código de despesa
                            if (item.cod_despesa_com_descricao || item.cod_despesa) {
                                var codDiv = document.createElement('div');
                                codDiv.style.cssText = 'margin-bottom: 0.75rem;';
                                codDiv.innerHTML = '<strong style="color: #7f8c8d; font-size: 0.9rem;">Código no orçamento:</strong> <span style="color: #2c3e50;">' + escapeHtml(item.cod_despesa_com_descricao || item.cod_despesa || '—') + '</span>';
                                itemDiv.appendChild(codDiv);
                            }

                            // Data da despesa
                            if (item.data_despesa) {
                                var dataDiv = document.createElement('div');
                                dataDiv.style.cssText = 'margin-bottom: 0.75rem;';
                                dataDiv.innerHTML = '<strong style="color: #7f8c8d; font-size: 0.9rem;">Data da despesa:</strong> <span style="color: #2c3e50;">' + escapeHtml(item.data_despesa) + '</span>';
                                itemDiv.appendChild(dataDiv);
                            }

                            // Descrição
                            if (item.descricao) {
                                var descDiv = document.createElement('div');
                                descDiv.style.cssText = 'margin-bottom: 0.75rem; width: 100%; min-width: 0; max-width: 100%; box-sizing: border-box;';
                                var descLabel = document.createElement('strong');
                                descLabel.style.cssText = 'color: #7f8c8d; font-size: 0.9rem; display: block; margin-bottom: 0.35rem;';
                                descLabel.textContent = 'Descri\u00e7\u00e3o:';
                                var descText = document.createElement('span');
                                descText.style.cssText = 'color: #2c3e50; display: block; width: 100%; white-space: pre-wrap; word-break: break-word; overflow-wrap: anywhere; box-sizing: border-box;';
                                descText.textContent = item.descricao;
                                descDiv.appendChild(descLabel);
                                descDiv.appendChild(descText);
                                itemDiv.appendChild(descDiv);
                            }

                            // Anexo
                            if (item.anexo_url) {
                                var anexoDiv = document.createElement('div');
                                anexoDiv.style.cssText = 'margin-top: 0.75rem; padding-top: 0.75rem; border-top: 1px solid #e1e8ed;';
                                var anexoLink = document.createElement('a');
                                anexoLink.href = item.anexo_url;
                                anexoLink.target = '_blank';
                                anexoLink.rel = 'noopener';
                                anexoLink.style.cssText = 'color: #3498db; text-decoration: none; font-weight: 600;';
                                anexoLink.textContent = item.anexo_nome || 'Visualizar anexo';
                                anexoDiv.innerHTML = '<strong style="color: #7f8c8d; font-size: 0.9rem;">📎 Anexo:</strong> ';
                                anexoDiv.appendChild(anexoLink);
                                itemDiv.appendChild(anexoDiv);
                            }

                            itensContainer.appendChild(itemDiv);
                        });
                    } else {
                        itensContainer.innerHTML = '<span>—</span>';
                    }

                    detalheTotal.textContent = 'R$ ' + formatarValor(data.valor_total);

                    // Mostrar nome do gestor em destaque
                    var detalheGestorDestaque = document.getElementById('detalhe-gestor-destaque-text');
                    if (detalheGestorDestaque) {
                        detalheGestorDestaque.textContent = data.nome_gestor || '—';
                    }

                    // Mostrar dados de pagamento
                    var pagamentoContent = document.getElementById('detalhe-pagamento-content');
                    var pagamentoHtml = '';
                    if (data.forma_pagamento) {
                        if (data.forma_pagamento === 'PIX') {
                            pagamentoHtml = '<div class="detalhe-campos">';
                            pagamentoHtml += '<p><strong>Forma de Pagamento:</strong> PIX</p>';
                            if (data.pix_chave) pagamentoHtml += '<p><strong>Chave PIX:</strong> ' + escapeHtml(data.pix_chave || '-') + '</p>';
                            if (data.pix_banco) pagamentoHtml += '<p><strong>Banco:</strong> ' + escapeHtml(data.pix_banco || '-') + '</p>';
                            if (data.pix_cpf) pagamentoHtml += '<p><strong>CPF/CNPJ:</strong> ' + escapeHtml(data.pix_cpf || '-') + '</p>';
                            pagamentoHtml += '</div>';
                        } else if (data.forma_pagamento === 'TRANSFERENCIA') {
                            pagamentoHtml = '<div class="detalhe-campos">';
                            pagamentoHtml += '<p><strong>Forma de Pagamento:</strong> Transferência Bancária</p>';
                            if (data.transf_banco) {
                                // Mostrar o nome do banco (já está salvo, não precisa verificar se é "Outro")
                                pagamentoHtml += '<p><strong>Banco:</strong> ' + escapeHtml(data.transf_banco || '-') + '</p>';
                            }
                            // Se for Carteira Digital, mostrar os dados da carteira digital
                            if (data.transf_banco === 'Carteira Digital') {
                                if (data.transf_conta_numero) {
                                    pagamentoHtml += '<p><strong>Chave (E-mail, CPF ou Telefone):</strong> ' + escapeHtml(data.transf_conta_numero || '-') + '</p>';
                                }
                            } else {
                                // Para banco tradicional, mostrar agência, tipo de conta e número
                                if (data.transf_agencia) pagamentoHtml += '<p><strong>Agência:</strong> ' + escapeHtml(data.transf_agencia || '-') + '</p>';
                                if (data.transf_conta_tipo) {
                                    var tipoConta = data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança';
                                    pagamentoHtml += '<p><strong>Tipo de Conta:</strong> ' + tipoConta + '</p>';
                                }
                                if (data.transf_conta_numero) pagamentoHtml += '<p><strong>Conta:</strong> ' + escapeHtml(data.transf_conta_numero || '-') + '</p>';
                            }
                            if (data.transf_cpf) pagamentoHtml += '<p><strong>CPF/CNPJ:</strong> ' + escapeHtml(data.transf_cpf || '-') + '</p>';
                            pagamentoHtml += '</div>';
                        }
                    } else {
                        pagamentoHtml = '<p style="color: #7f8c8d;">Nenhum dado de pagamento informado.</p>';
                    }
                    pagamentoContent.innerHTML = pagamentoHtml;

                    // Mostrar status descritivo
                    var statusContent = document.getElementById('detalhe-status-content');
                    var statusLabel = '';
                    var statusBg = '';
                    var statusColor = '';
                    var statusIcon = '';

                    if (data.status_descritivo === 'aguardando_gestor') {
                        statusLabel = 'Aguardando aprovação de gestor';
                        statusBg = '#fef3c7';
                        statusColor = '#d69e2e';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'aguardando_gestor_admin') {
                        statusLabel = 'Aguardando aprovação de gestor administrativo';
                        statusBg = '#bee3f8';
                        statusColor = '#3182ce';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'aguardando_pagamento') {
                        statusLabel = 'Aprovado - Aguardando pagamento';
                        statusBg = '#d1ecf1';
                        statusColor = '#0c5460';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'pagamento_agendado') {
                        statusLabel = 'Solicitação aprovada - Pagamento agendado';
                        statusBg = '#d1ecf1';
                        statusColor = '#0c5460';
                        statusIcon = '📅';
                    } else if (data.status_descritivo === 'pago_aguardando_assinaturas') {
                        statusLabel = '⏳ Pago - Aguardando assinaturas';
                        statusBg = '#fff3cd';
                        statusColor = '#856404';
                        statusIcon = '⏳';
                    } else if (data.status_descritivo === 'aprovado') {
                        statusLabel = 'Aprovado';
                        statusBg = '#c6f6d5';
                        statusColor = '#38a169';
                        statusIcon = '✓';
                    } else if (data.status_descritivo === 'rascunho') {
                        statusLabel = 'Rascunho — solicitação não enviada';
                        statusClass = 'status-rascunho';
                    } else if (data.status_descritivo === 'rejeitado' || data.status_descritivo === 'rejeitado_gestor' || data.status_descritivo === 'rejeitado_gestor_admin') {
                        statusLabel = 'Rejeitado';
                        statusBg = '#fed7d7';
                        statusColor = '#e53e3e';
                        statusIcon = '✗';
                    } else if (data.status_descritivo === 'concluido') {
                        statusLabel = 'Concluído';
                        statusBg = '#d5f4e6';
                        statusColor = '#1e8449';
                        statusIcon = '✓';
                    } else {
                        // Fallback para status desconhecido
                        statusLabel = data.status_descritivo || 'Status desconhecido';
                        statusBg = '#e1e8ed';
                        statusColor = '#7f8c8d';
                        statusIcon = '?';
                    }

                    var statusHtml = '<div style="background: ' + statusBg + '; border-left: 4px solid ' + statusColor + '; padding: 1rem 1.25rem; border-radius: 6px;"><div style="display: flex; align-items: center; gap: 0.5rem;"><span style="font-size: 1.5rem;">' + statusIcon + '</span><strong style="color: ' + statusColor + '; font-size: 1.1rem;">' + escapeHtml(statusLabel) + '</strong></div>';

                    // Adicionar informações de assinatura DocuSign se aguardando assinatura
                    if (data.status_descritivo === 'pago_aguardando_assinaturas' && data.status_docusign && data.status_docusign.aguardando_assinatura && data.status_docusign.aguardando_assinatura.length > 0) {
                        var nomesAguardando = data.status_docusign.aguardando_assinatura.map(function(s) { return s.nome; }).join(', ');
                        statusHtml += '<div style="margin-top: 0.75rem; padding-top: 0.75rem; border-top: 1px solid rgba(0,0,0,0.1);"><small style="color: #856404;">Aguardando assinatura de: ' + escapeHtml(nomesAguardando) + '</small></div>';
                    }

                    statusHtml += '</div>';
                    statusContent.innerHTML = statusHtml;

                    // Mostrar motivo de rejeição se aplicável
                    var motivoDiv = document.getElementById('detalhe-motivo-rejeicao');
                    var motivoTexto = document.getElementById('detalhe-motivo-texto');
                    if ((data.status_descritivo === 'rejeitado' || data.status_descritivo === 'rejeitado_gestor' || data.status_descritivo === 'rejeitado_gestor_admin') && data.motivo_rejeicao) {
                        motivoDiv.style.display = 'block';
                        motivoTexto.textContent = data.motivo_rejeicao;
                    } else {
                        motivoDiv.style.display = 'none';
                    }

                    // Mostrar histórico de alterações se houver (sempre que houver histórico, não apenas quando rejeitada)
                    var historicoDiv = document.getElementById('detalhe-historico');
                    if (historicoDiv && data.historico && data.historico.length > 0) {
                        var historicoHtml = '<h3 style="margin: 0 0 1rem; color: #2c3e50; font-size: 1.1rem; font-weight: 600;">Histórico de Alterações</h3>';
                        historicoHtml += '<div style="background: #f8f9fa; border-radius: 6px; padding: 1rem;">';
                        data.historico.forEach(function(hist) {
                            historicoHtml += '<div style="margin-bottom: 1rem; padding-bottom: 1rem; border-bottom: 1px solid #e1e8ed;">';
                            historicoHtml += '<div style="display: flex; justify-content: space-between; align-items: start; margin-bottom: 0.5rem;">';
                            historicoHtml += '<strong style="color: #34495e; font-size: 0.95rem;">' + escapeHtml(hist.acao || '') + '</strong>';
                            historicoHtml += '<span style="color: #7f8c8d; font-size: 0.85rem;">' + escapeHtml(hist.data || '') + '</span>';
                            historicoHtml += '</div>';
                            if (hist.descricao) {
                                var descricao = hist.descricao || '';
                                // Se contém "Alterações realizadas:", separar cada alteração por linha
                                if (descricao.indexOf('Alterações realizadas:') !== -1) {
                                    var partes = descricao.split('Alterações realizadas:');
                                    var textoAntes = partes[0];
                                    var alteracoes = partes[1] || '';

                                    historicoHtml += '<p style="margin: 0.25rem 0; color: #2c3e50; font-size: 0.9rem; line-height: 1.5;">' + escapeHtml(textoAntes) + '</p>';

                                    if (alteracoes) {
                                        // Separar por ponto e vírgula e criar uma lista
                                        var listaAlteracoes = alteracoes.split(';').map(function(a) { return a.trim(); }).filter(function(a) { return a.length > 0; });
                                        if (listaAlteracoes.length > 0) {
                                            historicoHtml += '<div style="margin: 0.5rem 0; padding-left: 1rem;">';
                                            historicoHtml += '<strong style="color: #34495e; font-size: 0.9rem;">Alterações realizadas:</strong>';
                                            historicoHtml += '<ul style="margin: 0.5rem 0 0; padding-left: 1.5rem; color: #2c3e50; font-size: 0.9rem; line-height: 1.8;">';
                                            listaAlteracoes.forEach(function(alt) {
                                                historicoHtml += '<li style="margin-bottom: 0.25rem;">' + escapeHtml(alt) + '</li>';
                                            });
                                            historicoHtml += '</ul>';
                                            historicoHtml += '</div>';
                                        }
                                    }
                                } else {
                                    historicoHtml += '<p style="margin: 0.25rem 0; color: #2c3e50; font-size: 0.9rem; line-height: 1.5;">' + escapeHtml(descricao) + '</p>';
                                }
                            }
                            historicoHtml += '<p style="margin: 0.25rem 0 0; color: #7f8c8d; font-size: 0.85rem;">Por: ' + escapeHtml(hist.usuario || 'Sistema') + '</p>';
                            historicoHtml += '</div>';
                        });
                        historicoHtml += '</div>';
                        historicoDiv.innerHTML = historicoHtml;
                        historicoDiv.style.display = 'block';
                    } else if (historicoDiv) {
                        historicoDiv.style.display = 'none';
                    }

                    abrirModal();
                })
                .catch(function() {
                    hideLoading();
                });
        });
    });

    if (btnFechar) btnFechar.addEventListener('click', fecharModal);
    modal.addEventListener('click', function(e) { if (e.target === modal) fecharModal(); });
})();
