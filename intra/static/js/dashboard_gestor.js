// Gráficos, listas e exportação do dashboard.
(function () {
    const reais = valor => `R$ ${formatarValor(valor)}`;
    const porcento = valor => `${Number(valor || 0).toFixed(1).replace('.', ',')}%`;
    const pedidos = total => `${total} pedido${total === 1 ? '' : 's'}`;

    // Listas de pedidos, abertas pelos quatro números do topo
    const conteudo = document.getElementById('lista-conteudo');
    const TITULOS = { total: 'Todos os pedidos', concluidos: 'Concluídos', em_processo: 'Em processo', rejeitados: 'Rejeitados' };
    let listaAtual = null;

    function linha(s) {
        return `<tr>
            <td><button type="button" class="btn-link js-ver" data-pk="${s.pk}">${escapeHtml(s.nome_solicitante)}</button>
                <small>#${s.pk} · ${escapeHtml(s.centro_custo)} · ${escapeHtml(s.data_exibicao)}</small></td>
            <td data-label="Valor" class="valor">${reais(s.valor_total)}</td>
            <td data-label="Situação">${etiqueta(s.situacao)}</td></tr>`;
    }

    function tabela(d) {
        if (!d.solicitacoes.length) return '<p class="vazio">Nenhum pedido.</p>';
        const pagina = (numero, nome) => `<button type="button" class="btn btn-small" data-pagina="${numero}">${nome}</button>`;
        return `<div class="tabela-wrapper"><table class="tabela tabela-cartoes">
            <thead><tr><th>Pedido</th><th class="valor">Valor</th><th>Situação</th></tr></thead>
            <tbody>${d.solicitacoes.map(linha).join('')}</tbody></table></div>
            <div class="paginacao"><span>${pedidos(d.total)}</span>
            <div class="acoes">${d.has_previous ? pagina(d.previous_page_number, 'Anterior') : ''}
            <span>Página ${d.page} de ${d.num_pages}</span>
            ${d.has_next ? pagina(d.next_page_number, 'Próxima') : ''}</div></div>`;
    }

    async function abrirLista(lista, pagina = 1) {
        const { tipo, status, titulo } = listaAtual = lista;
        document.getElementById('lista-titulo').textContent = titulo || TITULOS[tipo];
        conteudo.innerHTML = '<p class="vazio">Carregando...</p>';
        abrirJanela('janela-lista');
        const busca = new URLSearchParams(location.search);
        busca.set('status_type', tipo);
        if (status) busca.set('status', status);
        busca.set('page', pagina);
        let html;
        try {
            const resposta = await fetch(`${TELA.urlSolicitacoesJson}?${busca}`);
            if (!resposta.ok) throw new Error(resposta.status);
            html = tabela(await resposta.json());
        } catch (erro) {
            console.error(erro);
            html = '<p class="aviso aviso-vermelho">Não foi possível abrir a lista. Tente de novo.</p>';
        }
        if (listaAtual === lista) conteudo.innerHTML = html;
    }

    document.querySelectorAll('[data-lista]').forEach(botao => {
        botao.addEventListener('click', () => abrirLista({ tipo: botao.dataset.lista, status: botao.dataset.status, titulo: botao.dataset.titulo }));
    });
    conteudo.addEventListener('click', e => {
        const pagina = e.target.closest('[data-pagina]')?.dataset.pagina;
        if (pagina) abrirLista(listaAtual, pagina);
    });

    // Exportação
    async function baixar(url, dados, nomePadrao) {
        const resposta = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': document.body.dataset.csrf },
            body: JSON.stringify(dados),
        });
        if (resposta.redirected) throw new Error('Sua sessão terminou. Entre de novo e atualize esta página para exportar.');
        // Quem entrou de novo em outra aba tem um código de segurança novo, e esta tela ainda manda o antigo.
        if (resposta.status === 403) throw new Error('Esta tela ficou aberta enquanto você saiu ou entrou de novo. Atualize a página e exporte outra vez.');
        if (!resposta.ok) {
            const motivo = resposta.status === 409 ? (await resposta.json()).erro : '';
            throw new Error(motivo || 'Não foi possível gerar o arquivo. Tente de novo.');
        }
        const nome = /filename="?([^"]+)"?/.exec(resposta.headers.get('Content-Disposition') || '')?.[1];
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await resposta.blob());
        link.download = nome || nomePadrao;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        return resposta.headers;
    }

    async function exportar(botao, tarefa) {
        botao.disabled = true;
        showLoading('Gerando arquivo...');
        try {
            await tarefa();
        } catch (erro) {
            console.error(erro);
            // TypeError é do navegador, em inglês: a conexão caiu.
            showError(erro instanceof TypeError ? 'Não foi possível gerar o arquivo. Confira a internet e tente de novo.' : erro.message);
        } finally {
            botao.disabled = false;
            hideLoading();
        }
    }

    const campo = id => document.getElementById(id);

    campo('btn-abrir-pptx').addEventListener('click', () => {
        campo('subtitulo_capa').value = TELA.descricao;
        abrirJanela('janela-pptx');
    });

    campo('form-pptx').addEventListener('submit', e => {
        e.preventDefault();
        const graficos = [...e.target.querySelectorAll('[name="chart"]:checked')]
            .map(caixa => ({ title: caixa.parentElement.textContent.trim(), canvas: campo(caixa.value) }))
            .filter(grafico => grafico.canvas)
            .map(({ title, canvas }) => ({ title, image_data_url: canvas.toDataURL('image/png') }));
        if (!graficos.length) {
            showError('Escolha ao menos um gráfico que tenha dados.');
            return;
        }
        exportar(e.submitter, async () => {
            await baixar(TELA.urlExportPptx, {
                titulo_capa: campo('titulo_capa').value || 'Dashboard de reembolsos',
                subtitulo_capa: campo('subtitulo_capa').value,
                charts: graficos,
            }, 'dashboard_reembolsos.pptx');
            fecharJanela(campo('janela-pptx'));
        });
    });

    campo('btn-exportar-excel').addEventListener('click', e => exportar(e.currentTarget, () => (
        baixar(TELA.urlExportExcel, { filtros: TELA.filtros }, 'dashboard_reembolsos.xlsx')
    )));

    campo('btn-abrir-contador').addEventListener('click', () => abrirJanela('janela-contador'));

    campo('form-contador').addEventListener('submit', e => {
        e.preventDefault();
        exportar(e.submitter, async () => {
            await baixar(TELA.urlContador, { inicio: campo('contador_inicio').value, fim: campo('contador_fim').value }, 'contador.xlsx');
            fecharJanela(campo('janela-contador'));
        });
    });

    campo('btn-abrir-relatorio').addEventListener('click', () => abrirJanela('janela-relatorio'));

    campo('form-relatorio').addEventListener('submit', e => {
        e.preventDefault();
        const filtros = { ...TELA.filtros, centro_custo: campo('relatorio_projeto').value, status: campo('relatorio_situacao').value };
        exportar(e.submitter, async () => {
            let parte = 1, de = 0, retrato = '', semAbrir = 0;
            do {
                if (parte > 1) showLoading(`Gerando a parte ${parte}...`);
                const cabecalhos = await baixar(TELA.urlRelatorio, { filtros, parte, de, retrato }, 'relatorio.pdf');
                de = Number(cabecalhos.get('X-Proximo'));
                retrato = cabecalhos.get('X-Retrato');
                semAbrir += Number(cabecalhos.get('X-Sem-Abrir'));
                parte += 1;
            } while (de);
            fecharJanela(campo('janela-relatorio'));
            if (semAbrir) showInfo(`O relatório foi gerado, mas ${semAbrir === 1 ? '1 comprovante não abriu' : `${semAbrir} comprovantes não abriram`}. No lugar, há uma página com o motivo.`, 0);
        });
    });

    // Gráficos. As cores são as das situações, iguais às do topo desta tela (dashboard_gestor.css).
    if (typeof Chart === 'undefined') {
        document.querySelectorAll('.chart-container').forEach(quadro => {
            quadro.innerHTML = '<p class="vazio">O gráfico não carregou. Os números da tela e a planilha estão certos.</p>';
        });
        return;
    }
    const COR = { concluido: '#2f855a', processo: '#3a74c0', rejeitado: '#c2453a' };
    const COR_DA_ETAPA = {
        AGUARDANDO_GESTOR_ADMIN: '#d08a1d', AGUARDANDO_PAGAMENTO: '#4a97d6', PAGAMENTO_AGENDADO: '#1f4e96',
        PAGO_AGUARDANDO_ASSINATURAS: '#8a5fc4',
    };
    const MARCA = getComputedStyle(document.documentElement).getPropertyValue('--marca').trim();
    const TIPOS = ['#4d63c9', '#14a3a8', '#a3478c', '#8a9a1f', '#5a3fa0', '#e07b4f', '#2f7fb0', '#d77fb0']; // nenhuma é cor de situação

    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.color = '#566573';
    Chart.defaults.maintainAspectRatio = false;
    Chart.defaults.plugins.legend.labels.usePointStyle = true;

    function desenhar(id, tipo, labels, datasets, { texto, eixo, opcoes = {} }) {
        const canvas = campo(id);
        if (!canvas || !labels.length) return;
        const grade = { color: '#edf0f3' };
        const deitado = opcoes.indexAxis === 'y';
        const valores = { beginAtZero: true, grid: grade, ticks: { callback: eixo }, ...(eixo === porcentoInteiro ? { max: 100 } : {}) };
        const nomes = { grid: { display: false }, ticks: { autoSkip: false } };
        new Chart(canvas, {
            type: tipo,
            data: { labels, datasets },
            options: {
                ...opcoes,
                ...(eixo ? { scales: deitado ? { x: valores, y: nomes } : { x: nomes, y: valores } } : {}),
                plugins: {
                    legend: { display: !eixo || datasets.length > 1, position: eixo ? 'top' : 'right' },
                    tooltip: { callbacks: { label: texto } },
                },
            },
        });
    }

    const porcentoInteiro = valor => `${valor}%`;
    const reaisCurto = valor => `R$ ${Number(valor).toLocaleString('pt-BR', { notation: 'compact' })}`;
    const parte = c => porcento((c.parsed / c.dataset.data.reduce((a, b) => a + b, 0)) * 100);

    // Tipos de despesa do maior para o menor; do oitavo em diante, somados em "Outros".
    const tipos = TELA.tipos.map(t => ({ nome: t.tipo, valor: t.valor })).sort((a, b) => b.valor - a.valor);
    const fatias = tipos.length > 8
        ? [...tipos.slice(0, 7), { nome: 'Outros', valor: tipos.slice(7).reduce((soma, t) => soma + t.valor, 0) }]
        : tipos;
    desenhar('tipoDespesaChart', 'doughnut', fatias.map(t => t.nome), [{ data: fatias.map(t => t.valor), backgroundColor: TIPOS }], {
        texto: c => ` ${reais(c.parsed)} (${parte(c)})`,
        opcoes: { cutout: '62%' },
    });

    const partes = [
        ...TELA.etapas.map(e => ({ nome: e.nome, total: e.count, cor: COR_DA_ETAPA[e.status] || '#7d8b99' })),
        { nome: 'Concluído', total: TELA.numeros.count_concluido, cor: COR.concluido },
        { nome: 'Rejeitado', total: TELA.numeros.count_rejeitado, cor: COR.rejeitado },
    ].filter(p => p.total);
    desenhar('statusGeralChart', 'doughnut', partes.map(p => `${p.nome} (${p.total})`), [{
        data: partes.map(p => p.total),
        backgroundColor: partes.map(p => p.cor),
    }], { texto: c => ` ${pedidos(c.parsed)} (${parte(c)})`, opcoes: { cutout: '62%' } });

    const serie = (label, data, cor) => ({ label, data, borderColor: cor, backgroundColor: cor, borderWidth: 2, tension: 0.25 });
    desenhar('evolucaoMensalChart', 'line', TELA.meses.map(m => m.nome), [
        serie('Concluídos', TELA.meses.map(m => m.concluido), COR.concluido),
        serie('Em processo', TELA.meses.map(m => m.em_processo), COR.processo),
        serie('Rejeitados', TELA.meses.map(m => m.rejeitado), COR.rejeitado),
    ], { texto: c => ` ${c.dataset.label}: ${reais(c.parsed.y)}`, eixo: reaisCurto });

    const barras = (label, data, cor) => ({ label, data, backgroundColor: cor, borderRadius: 3, maxBarThickness: 26 });
    desenhar('comparacaoAreasChart', 'bar', TELA.areas.slice(0, 15).map(a => a.centro_label), [
        barras('Concluídos', TELA.areas.slice(0, 15).map(a => a.concluido_total), COR.concluido),
        barras('Rejeitados', TELA.areas.slice(0, 15).map(a => a.rejeitado_total), COR.rejeitado),
    ], { texto: c => ` ${c.dataset.label}: ${reais(c.parsed.y)}`, eixo: reaisCurto });

    // As dez maiores áreas em cada medida, em barras deitadas para o nome caber.
    function dezMaiores(id, itens, cor, texto, eixo) {
        const maiores = itens.filter(i => i.valor > 0).sort((a, b) => b.valor - a.valor).slice(0, 10);
        if (!maiores.length) campo(id)?.parentElement.replaceChildren(Object.assign(document.createElement('p'), { className: 'vazio', textContent: 'Nada para mostrar: todas as áreas estão em zero.' }));
        desenhar(id, 'bar', maiores.map(i => i.nome), [barras('', maiores.map(i => i.valor), cor)], {
            texto: c => ` ${texto(c.parsed.x)}`, eixo, opcoes: { indexAxis: 'y' },
        });
    }
    const areas = medida => TELA.areas.map(a => ({ nome: a.centro_label, valor: a[medida] }));
    dezMaiores('taxaAprovacaoChart', areas('taxa_aprovacao'), COR.concluido, porcento, porcentoInteiro);
    dezMaiores('taxaRejeicaoChart', areas('taxa_rejeicao'), COR.rejeitado, porcento, porcentoInteiro);
    dezMaiores('valorTotalAreaChart', areas('total_geral'), MARCA, reais, reaisCurto);
    dezMaiores('valorTotalTipoDespesaChart', tipos, MARCA, reais, reaisCurto);
})();
