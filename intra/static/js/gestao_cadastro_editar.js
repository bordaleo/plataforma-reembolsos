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
        btnEditar.style.display = '';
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
        btnEditar.style.display = '';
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
