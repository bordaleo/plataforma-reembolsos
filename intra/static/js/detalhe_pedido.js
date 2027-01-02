// Janela com o pedido completo, igual em todas as telas. Abre por qualquer elemento .js-ver com data-pk.
(function () {
    const janela = document.getElementById('janela-detalhe');
    const conteudo = document.getElementById('detalhe-conteudo');

    // Lista "nome: valor"; o que está vazio não aparece.
    const dados = linhas => {
        const html = linhas.filter(([, valor]) => valor).map(([nome, valor]) =>
            `<dt>${escapeHtml(nome)}</dt><dd>${escapeHtml(valor)}</dd>`).join('');
        return `<dl class="dados">${html}</dl>`;
    };
    const parte = (titulo, html, classe) => `<section class="detalhe-parte ${classe}"><h3>${titulo}</h3>${html}</section>`;

    // Onde o pedido está: cada etapa com a data em que passou.
    const ESTADOS = { feita: 'feito', agora: 'está aqui', recusada: 'rejeitado', espera: 'ainda não' };
    const caminho = etapas => `<ol class="caminho">${etapas.map(e => `<li class="${e.estado}"${e.estado === 'agora' ? ' aria-current="step"' : ''}>
        <strong>${escapeHtml(e.nome)}</strong> <small>${escapeHtml(e.quando || ESTADOS[e.estado])}</small></li>`).join('')}</ol>`;

    function pagamento(d) {
        if (d.forma_pagamento === 'PIX') {
            return [['Forma', 'PIX'], ['Chave', d.pix_chave], ['Banco', d.pix_banco], ['CPF/CNPJ', d.pix_cpf]];
        }
        if (d.forma_pagamento !== 'TRANSFERENCIA') return [];
        const inicio = [['Forma', 'Transferência'], ['Banco', d.transf_banco]];
        const fim = [['CPF/CNPJ', d.transf_cpf]];
        if (d.transf_banco === 'Carteira Digital') return [...inicio, ['Chave', d.transf_conta_numero], ...fim];
        const tipo = { CORRENTE: 'Conta corrente', POUPANCA: 'Poupança' }[d.transf_conta_tipo] || d.transf_conta_tipo;
        return [...inicio, ['Agência', d.transf_agencia], ['Tipo de conta', tipo], ['Conta', d.transf_conta_numero], ...fim];
    }

    function item(i) {
        const anexo = i.anexo_url
            ? `<a href="${escapeHtml(i.anexo_url)}" target="_blank" rel="noopener">Abrir comprovante</a>`
            : '<span class="texto-suave">Sem comprovante</span>';
        return `<div class="detalhe-item">
            <div class="detalhe-item-topo"><span>${escapeHtml(i.tipo_despesa)}</span><span>R$ ${formatarValor(i.valor)}</span></div>
            ${dados([
                ['Data', i.data_despesa],
                ['Código', i.cod_despesa_com_descricao || i.cod_despesa],
                ['Descrição', i.descricao],
                ['Distância', i.km ? `${String(i.km).replace('.', ',')} km` : ''],
            ])}
            ${anexo}
            ${[i.repetido, i.nota_de].filter(Boolean).map(t => `<div class="aviso aviso-ambar">${escapeHtml(t)}</div>`).join('')}</div>`;
    }

    function mudanca(h) {
        const inicio = 'Alterações realizadas:';
        let texto = `<div class="texto-livre">${escapeHtml(h.descricao)}</div>`;
        if (h.descricao?.startsWith(inicio)) {
            const linhas = h.descricao.slice(inicio.length).split(';').filter(l => l.trim());
            texto = `<ul>${linhas.map(l => `<li>${escapeHtml(l.trim())}</li>`).join('')}</ul>`;
        }
        const [dia, hora] = h.data.split(' ');
        const cor = /reje|recus|desfei|exclu/i.test(h.acao) ? 'ruim' : /aprova|pagamento realizado|assinad|conclu/i.test(h.acao) ? 'bom' : '';
        return `<li class="${cor}"><time>${escapeHtml(dia)}<small>${escapeHtml(hora)}</small></time>
            <div><strong>${escapeHtml(h.acao)}</strong>${texto}<small>${escapeHtml(h.usuario)}</small></div></li>`;
    }

    const decisao = a => (a?.aprovado_em ? `${a.aprovado_por_nome || a.aprovado_por_email} em ${a.aprovado_em}` : '');

    function montar(pk, d) {
        const voltar = encodeURIComponent(location.pathname + location.search);
        const botoes = [];
        if (d.status_descritivo !== 'rascunho') {
            botoes.push(`<a class="btn btn-small" href="/reembolso/${pk}/pdf/" target="_blank" rel="noopener">Abrir PDF</a>`);
        }
        if (d.pode_modificar) {
            botoes.push(`<a class="btn btn-small" href="/reembolso/${pk}/editar-admin/?next=${voltar}">Modificar</a>`);
        }
        const faltam = (d.status_docusign?.aguardando_assinatura || []).map(p => p.nome).join(', ');
        return `
            <div class="card-header">${etiqueta(d.situacao)}<div class="acoes">${botoes.join('')}</div></div>
            ${d.caminho.length ? caminho(d.caminho) : ''}
            ${d.motivo_rejeicao ? `<div class="aviso aviso-vermelho"><h3>Motivo da rejeição</h3><p class="texto-livre">${escapeHtml(d.motivo_rejeicao)}</p></div>` : ''}
            <div class="detalhe-lado">${dados([
                ['Valor total', `R$ ${formatarValor(d.valor_total)}`],
                ['Solicitante', d.solicitante && [d.solicitante.nome, d.solicitante.email].filter(Boolean).join(' · ')],
                ['Centro de custo', d.centro_custo],
                ['Enviado em', !d.caminho.length && d.criado_em], // já está no caminho
                ['Gestor', d.nome_gestor],
                ['Decisão do gestor', decisao(d.aprovacao_gestor)],
                ['Decisão do financeiro', decisao(d.aprovacao_gestor_admin)],
                ['Pagamento agendado', d.data_pagamento_programada],
                [d.status_docusign?.aviso ? 'Assinatura' : 'Falta assinar', d.status_docusign?.aviso || faltam],
            ])}
            ${pagamento(d).length ? parte('Dados para pagamento', dados(pagamento(d)), 'detalhe-pagamento') : ''}</div>
            ${parte('Despesas', (d.itens.map(item).join('') || '<p class="texto-suave">Nenhuma despesa.</p>')
                + `<p class="detalhe-total"><span>Total</span> <strong>R$ ${formatarValor(d.valor_total)}</strong></p>`, 'detalhe-despesas')}
            ${d.historico.length ? parte('Histórico', `<ol class="detalhe-historico">${d.historico.map(mudanca).join('')}</ol>`, 'detalhe-historia') : ''}`;
    }

    async function abrir(pk) {
        document.getElementById('detalhe-titulo').textContent = `Pedido #${pk}`;
        conteudo.innerHTML = '<p class="vazio">Carregando...</p>';
        abrirJanela(janela.id);
        janela.dataset.pk = pk;
        let html;
        try {
            const resposta = await fetch(`/reembolso/${pk}/${janela.dataset.endereco}/`);
            const d = await resposta.json();
            html = d.error ? `<p class="aviso aviso-vermelho">${escapeHtml(d.error)}</p>` : montar(pk, d);
        } catch (erro) {
            console.error(erro);
            html = '<p class="aviso aviso-vermelho">Não foi possível abrir o pedido. Tente de novo.</p>';
        }
        // Outro pedido pode ter sido aberto enquanto este carregava.
        if (janela.dataset.pk === pk) conteudo.innerHTML = html;
    }

    document.addEventListener('click', e => {
        const alvo = e.target.closest('.js-ver');
        if (alvo) abrir(alvo.dataset.pk);
    });
})();
