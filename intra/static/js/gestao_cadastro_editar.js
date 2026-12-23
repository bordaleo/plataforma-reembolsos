(function() {
    const btnEditar = document.getElementById('btn-editar-acesso');
    const btnCancelar = document.getElementById('btn-cancelar-acesso');
    const viewMode = document.getElementById('view-mode-acesso');
    const editMode = document.getElementById('edit-mode-acesso');
    const hasErrors = !!document.querySelector('#edit-mode-acesso .errorlist');
    if (hasErrors) {
        viewMode.classList.add('hidden');
        editMode.classList.add('active');
        btnEditar.style.display = 'none';
    }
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
})();

(function() {
    const tipoPessoa = document.getElementById('id_tipo_pessoa');
    const pfFields = document.getElementById('pf-fields-acesso');
    const pjFields = document.getElementById('pj-fields-acesso');
    const nomeHidden = document.getElementById('id_nome_solicitante');
    const nomePf = document.getElementById('id_nome_solicitante_pf');
    const nomePj = document.getElementById('id_nome_solicitante_pj');
    const cnpj = document.getElementById('id_cnpj');
    const form = document.getElementById('edit-mode-acesso');

    function mascaraCNPJ(value) {
        let n = value.replace(/\D/g, '').substring(0, 14);
        if (n.length <= 2) return n;
        if (n.length <= 5) return n.substring(0, 2) + '.' + n.substring(2);
        if (n.length <= 8) return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5);
        if (n.length <= 12) return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5, 8) + '/' + n.substring(8);
        return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5, 8) + '/' + n.substring(8, 12) + '-' + n.substring(12, 14);
    }
    function syncFromHidden() {
        const valor = nomeHidden ? (nomeHidden.value || '') : '';
        if (nomePf) nomePf.value = valor;
        if (nomePj) nomePj.value = valor;
    }
    function syncToHidden() {
        if (!nomeHidden || !tipoPessoa) return;
        if (tipoPessoa.value === 'PJ' && nomePj) nomeHidden.value = nomePj.value.trim();
        else if (tipoPessoa.value === 'PF' && nomePf) nomeHidden.value = nomePf.value.trim();
    }
    function atualizarTipo() {
        const tipo = tipoPessoa ? tipoPessoa.value : '';
        if (pfFields) pfFields.style.display = tipo === 'PF' ? 'block' : 'none';
        if (pjFields) pjFields.style.display = tipo === 'PJ' ? 'block' : 'none';
        syncToHidden();
    }
    if (tipoPessoa) {
        syncFromHidden();
        atualizarTipo();
        tipoPessoa.addEventListener('change', atualizarTipo);
    }
    if (nomePf) nomePf.addEventListener('input', syncToHidden);
    if (nomePj) nomePj.addEventListener('input', syncToHidden);
    if (cnpj) {
        cnpj.addEventListener('input', function(e) { e.target.value = mascaraCNPJ(e.target.value); });
        if (cnpj.value) cnpj.value = mascaraCNPJ(cnpj.value);
    }
    if (form) form.addEventListener('submit', syncToHidden);
})();

(function() {
    const btnEditar = document.getElementById('btn-editar');
    const btnCancelar = document.getElementById('btn-cancelar');
    const viewMode = document.getElementById('view-mode');
    const editMode = document.getElementById('edit-mode');
    const hasErrors = !!document.querySelector('#edit-mode .errorlist');
    if (hasErrors) {
        viewMode.classList.add('hidden');
        editMode.classList.add('active');
        btnEditar.style.display = 'none';
    }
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
})();

(function() {
    const formaPagamento = document.getElementById('id_forma_pagamento');
    const pixFields = document.getElementById('pix-fields');
    const transferenciaFields = document.getElementById('transferencia-fields');
    function atualizar() {
        const forma = formaPagamento ? formaPagamento.value : '';
        if (pixFields) pixFields.style.display = forma === 'PIX' ? 'block' : 'none';
        if (transferenciaFields) transferenciaFields.style.display = forma === 'TRANSFERENCIA' ? 'block' : 'none';
    }
    if (formaPagamento) {
        formaPagamento.addEventListener('change', atualizar);
        atualizar();
    }
})();

(function() {
    function mascaraDoc(value) {
        let n = value.replace(/\D/g, '');
        if (n.length <= 11) {
            if (n.length <= 3) return n;
            if (n.length <= 6) return n.substring(0, 3) + '.' + n.substring(3);
            if (n.length <= 9) return n.substring(0, 3) + '.' + n.substring(3, 6) + '.' + n.substring(6);
            return n.substring(0, 3) + '.' + n.substring(3, 6) + '.' + n.substring(6, 9) + '-' + n.substring(9, 11);
        }
        n = n.substring(0, 14);
        if (n.length <= 2) return n;
        if (n.length <= 5) return n.substring(0, 2) + '.' + n.substring(2);
        if (n.length <= 8) return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5);
        if (n.length <= 12) return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5, 8) + '/' + n.substring(8);
        return n.substring(0, 2) + '.' + n.substring(2, 5) + '.' + n.substring(5, 8) + '/' + n.substring(8, 12) + '-' + n.substring(12, 14);
    }
    ['id_cpf_pix', 'id_cpf_transferencia'].forEach(function(id) {
        const el = document.getElementById(id);
        if (el) el.addEventListener('input', function(e) { e.target.value = mascaraDoc(e.target.value); });
    });
})();

(function() {
    const bancoPixSelect = document.getElementById('id_banco_pix_select');
    const bancoPixHidden = document.getElementById('id_banco_pix');
    const bancoTransfSelect = document.getElementById('id_banco_transf_select');
    const bancoHidden = document.getElementById('id_banco');

    function atualizarCarteira(isCarteira) {
        ['agencia-conta-group', 'conta-tipo-group', 'conta-numero-group'].forEach(function(id) {
            const el = document.getElementById(id);
            if (el) el.style.display = isCarteira ? 'none' : 'block';
        });
        const carteira = document.getElementById('carteira-digital-group');
        if (carteira) carteira.style.display = isCarteira ? 'block' : 'none';
    }

    if (bancoPixSelect && bancoPixHidden) {
        function syncPix() {
            const isOutro = bancoPixSelect.value === 'Outro';
            const group = document.getElementById('banco-pix-outro-group');
            const outro = document.getElementById('banco_pix_outro');
            if (group) group.style.display = isOutro ? 'block' : 'none';
            bancoPixHidden.value = isOutro ? (outro ? outro.value : '') : bancoPixSelect.value;
        }
        bancoPixSelect.addEventListener('change', syncPix);
        const outro = document.getElementById('banco_pix_outro');
        if (outro) {
            if (bancoPixSelect.value === 'Outro' && bancoPixHidden.value) outro.value = bancoPixHidden.value;
            outro.addEventListener('input', syncPix);
        }
        syncPix();
    }

    if (bancoTransfSelect && bancoHidden) {
        function syncTransf() {
            const isOutro = bancoTransfSelect.value === 'Outro';
            const group = document.getElementById('banco-transf-outro-group');
            const outro = document.getElementById('banco_transf_outro');
            if (group) group.style.display = isOutro ? 'block' : 'none';
            bancoHidden.value = isOutro ? (outro ? outro.value : '') : bancoTransfSelect.value;
            atualizarCarteira(bancoTransfSelect.value === 'Carteira Digital');
        }
        bancoTransfSelect.addEventListener('change', syncTransf);
        const outro = document.getElementById('banco_transf_outro');
        if (outro) {
            if (bancoTransfSelect.value === 'Outro' && bancoHidden.value) outro.value = bancoHidden.value;
            outro.addEventListener('input', syncTransf);
        }
        syncTransf();
    }
})();

document.querySelectorAll('.password-toggle').forEach(function(btn) {
    btn.addEventListener('click', function() {
        const input = document.getElementById(btn.getAttribute('data-target'));
        if (!input) return;
        input.type = input.type === 'password' ? 'text' : 'password';
    });
});

(function() {
    var modal = document.getElementById('modal-ver-solicitacao');
    var content = document.getElementById('solicitacao-content');
    var btnFechar = document.getElementById('modal-ver-solicitacao-fechar');

    function formatarValor(valor) {
        var n = parseFloat(valor || 0);
        return n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }

    function statusInfo(status) {
        if (status === 'aguardando_gestor') return { label: 'Aguardando aprovação de gestor', bg: '#fef3c7', color: '#d69e2e' };
        if (status === 'aguardando_gestor_admin') return { label: 'Aguardando aprovação de gestor administrativo', bg: '#bee3f8', color: '#3182ce' };
        if (status === 'aguardando_pagamento') return { label: 'Aprovado - Aguardando pagamento', bg: '#d1ecf1', color: '#0c5460' };
        if (status === 'pagamento_agendado') return { label: 'Solicitação aprovada - Pagamento agendado', bg: '#d1ecf1', color: '#0c5460' };
        if (status === 'pago_aguardando_assinaturas') return { label: 'Pago - Aguardando assinaturas', bg: '#fff3cd', color: '#856404' };
        if (status === 'rejeitado_gestor' || status === 'rejeitado_gestor_admin' || status === 'rejeitado') return { label: 'Rejeitado', bg: '#fed7d7', color: '#e53e3e' };
        if (status === 'concluido') return { label: 'Concluído', bg: '#d5f4e6', color: '#1e8449' };
        return { label: 'Em processo', bg: '#fef3c7', color: '#d69e2e' };
    }

    function abrirDetalhesSolicitacao(pk) {
        content.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
        modal.classList.add('aberto');
        modal.setAttribute('aria-hidden', 'false');
        if (typeof showLoading === 'function') showLoading('Carregando detalhes da solicitação...');

        fetch('/reembolso/' + pk + '/detalhe-gestor/')
            .then(function(r) { return r.json(); })
            .then(function(data) {
                if (typeof hideLoading === 'function') hideLoading();
                if (data.error) {
                    content.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">' + escapeHtml(data.error) + '</p>';
                    return;
                }

                var st = statusInfo(data.status_descritivo);
                var html = '<div class="detalhe-solicitacao">';
                html += '<div class="detalhe-solicitacao-item"><strong>ID da Solicitação</strong><span>#' + pk + '</span></div>';
                html += '<div class="detalhe-solicitacao-item"><strong>Data</strong><span>' + escapeHtml(data.criado_em || '—') + '</span></div>';
                html += '<div class="detalhe-solicitacao-item"><strong>Centro de custo</strong><span>' + escapeHtml(data.centro_custo || '—') + '</span></div>';
                html += '<div class="detalhe-solicitacao-item"><strong>Status</strong><span style="display:inline-block;padding:0.35rem 0.75rem;border-radius:4px;font-weight:600;background:' + st.bg + ';color:' + st.color + ';">' + escapeHtml(st.label) + '</span></div>';
                html += '<div class="detalhe-solicitacao-item"><strong>Valor total</strong><span>R$ ' + formatarValor(data.valor_total) + '</span></div>';
                html += '<div class="detalhe-solicitacao-item"><strong>Nome do Gestor</strong><span>' + escapeHtml(data.nome_gestor || '—') + '</span></div>';

                html += '<div style="margin-top:1.25rem;padding-top:1rem;border-top:2px solid #e1e8ed;"><strong style="color:#34495e;">Itens de Despesa</strong>';
                if (data.itens && data.itens.length) {
                    data.itens.forEach(function(item, index) {
                        html += '<div style="background:#f8f9fa;border:1px solid #e1e8ed;border-radius:8px;padding:1rem;margin-top:0.75rem;">';
                        html += '<div style="display:flex;justify-content:space-between;gap:0.75rem;margin-bottom:0.5rem;">';
                        html += '<span><strong>Item ' + (index + 1) + '</strong> — ' + escapeHtml(item.tipo_despesa || '—') + '</span>';
                        html += '<strong style="color:#27ae60;">R$ ' + formatarValor(item.valor || 0) + '</strong></div>';
                        if (item.cod_despesa_com_descricao || item.cod_despesa) {
                            html += '<div style="margin-bottom:0.35rem;"><span style="color:#7f8c8d;">Código:</span> ' + escapeHtml(item.cod_despesa_com_descricao || item.cod_despesa) + '</div>';
                        }
                        if (item.data_despesa) {
                            html += '<div style="margin-bottom:0.35rem;"><span style="color:#7f8c8d;">Data:</span> ' + escapeHtml(item.data_despesa) + '</div>';
                        }
                        if (item.descricao) {
                            html += '<div style="margin-bottom:0.35rem;white-space:pre-wrap;word-break:break-word;"><span style="color:#7f8c8d;">Descrição:</span> ' + escapeHtml(item.descricao) + '</div>';
                        }
                        if (item.anexo_url) {
                            html += '<div><a href="' + escapeHtml(item.anexo_url) + '" target="_blank" rel="noopener">📎 ' + escapeHtml(item.anexo_nome || 'Ver anexo') + '</a></div>';
                        }
                        html += '</div>';
                    });
                } else {
                    html += '<p style="color:#7f8c8d;margin:0.75rem 0 0;">Nenhum item.</p>';
                }
                html += '</div>';

                if (data.forma_pagamento) {
                    html += '<div style="margin-top:1.25rem;padding-top:1rem;border-top:2px solid #e1e8ed;"><strong style="color:#34495e;">Forma de Pagamento</strong>';
                    if (data.forma_pagamento === 'PIX') {
                        html += '<div style="margin-top:0.5rem;">PIX</div>';
                        if (data.pix_chave) html += '<div>Chave PIX: ' + escapeHtml(data.pix_chave) + '</div>';
                        if (data.pix_banco) html += '<div>Banco: ' + escapeHtml(data.pix_banco) + '</div>';
                        if (data.pix_cpf) html += '<div>CPF/CNPJ: ' + escapeHtml(data.pix_cpf) + '</div>';
                    } else if (data.forma_pagamento === 'TRANSFERENCIA') {
                        html += '<div style="margin-top:0.5rem;">Transferência Bancária</div>';
                        if (data.transf_banco) html += '<div>Banco: ' + escapeHtml(data.transf_banco) + '</div>';
                        if (data.transf_agencia) html += '<div>Agência: ' + escapeHtml(data.transf_agencia) + '</div>';
                        if (data.transf_conta_tipo) html += '<div>Tipo: ' + (data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança') + '</div>';
                        if (data.transf_conta_numero) html += '<div>Conta: ' + escapeHtml(data.transf_conta_numero) + '</div>';
                        if (data.transf_cpf) html += '<div>CPF/CNPJ: ' + escapeHtml(data.transf_cpf) + '</div>';
                    }
                    html += '</div>';
                }

                if (data.motivo_rejeicao) {
                    html += '<div style="margin-top:1.25rem;padding-top:1rem;border-top:2px solid #e1e8ed;"><strong style="color:#c0392b;">Motivo da rejeição</strong><div style="margin-top:0.5rem;white-space:pre-wrap;">' + escapeHtml(data.motivo_rejeicao) + '</div></div>';
                }

                html += '</div>';
                content.innerHTML = html;
            })
            .catch(function() {
                if (typeof hideLoading === 'function') hideLoading();
                content.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar dados.</p>';
            });
    }

    document.addEventListener('click', function(e) {
        // PDF não abre o modal
        if (e.target.closest('.btn-pdf-mini')) return;

        var alvo = e.target.closest('.btn-ver, .id-clicavel');
        if (!alvo) {
            alvo = e.target.closest('.solicitacao-linha');
        }
        if (!alvo) return;

        var pk = alvo.getAttribute('data-pk');
        if (pk) {
            e.preventDefault();
            abrirDetalhesSolicitacao(pk);
        }
    });

    if (btnFechar) {
        btnFechar.addEventListener('click', function() {
            modal.classList.remove('aberto');
            modal.setAttribute('aria-hidden', 'true');
        });
    }
    if (modal) {
        modal.addEventListener('click', function(e) {
            if (e.target === modal) {
                modal.classList.remove('aberto');
                modal.setAttribute('aria-hidden', 'true');
            }
        });
    }
})();
