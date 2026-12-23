// Gráficos, listas e exportação do dashboard.
(function () {
    const reais = valor => `R$ ${formatarValor(valor)}`;
    const porcento = valor => `${Number(valor || 0).toFixed(1).replace('.', ',')}%`;
    const pedidos = total => `${total} pedido${total === 1 ? '' : 's'}`;

    // Listas de pedidos, abertas pelos quatro números do topo
    const conteudo = document.getElementById('lista-conteudo');
    const TITULOS = { total: 'Todos os pedidos', concluidos: 'Concluídos', em_processo: 'Em processo', rejeitados: 'Rejeitados' };
    let listaAtual = '';

    function linha(s) {
        return `<tr>
            <td><button type="button" class="btn-link js-ver" data-pk="${s.pk}">${escapeHtml(s.nome_solicitante)}</button>
                <small>#${s.pk} · ${escapeHtml(s.centro_custo)} · ${escapeHtml(s.data_exibicao)}</small></td>
            <td data-label="Valor" class="valor">${reais(s.valor_total)}</td>
            <td data-label="Situação">${etiqueta(s.situacao)}</td></tr>`;
    }

    function lista(d) {
        if (!d.solicitacoes.length) return '<p class="vazio">Nenhum pedido.</p>';
        const pagina = (numero, nome) => `<button type="button" class="btn btn-small" data-pagina="${numero}">${nome}</button>`;
        return `<table class="tabela tabela-cartoes">
            <thead><tr><th>Pedido</th><th class="valor">Valor</th><th>Situação</th></tr></thead>
            <tbody>${d.solicitacoes.map(linha).join('')}</tbody></table>
            <div class="paginacao"><span>${pedidos(d.total)}</span>
            <div class="acoes">${d.has_previous ? pagina(d.previous_page_number, 'Anterior') : ''}
            <span>Página ${d.page} de ${d.num_pages}</span>
            ${d.has_next ? pagina(d.next_page_number, 'Próxima') : ''}</div></div>`;
    }

    async function abrirLista(tipo, pagina = 1) {
        listaAtual = tipo;
        document.getElementById('lista-titulo').textContent = TITULOS[tipo];
        conteudo.innerHTML = '<p class="vazio">Carregando...</p>';
        abrirJanela('janela-lista');
        const busca = new URLSearchParams(location.search);
        busca.set('status_type', tipo);
        busca.set('page', pagina);
        let html;
        try {
            const resposta = await fetch(`${TELA.urlSolicitacoesJson}?${busca}`);
            if (!resposta.ok) throw new Error(resposta.status);
            html = lista(await resposta.json());
        } catch (erro) {
            console.error(erro);
            html = '<p class="aviso aviso-vermelho">Não foi possível abrir a lista. Tente de novo.</p>';
        }
        if (listaAtual === tipo) conteudo.innerHTML = html;
    }

    document.querySelectorAll('[data-lista]').forEach(botao => {
        botao.addEventListener('click', () => abrirLista(botao.dataset.lista));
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
        if (!resposta.ok) throw new Error(`Exportação: ${resposta.status}`);
        const nome = /filename="?([^"]+)"?/.exec(resposta.headers.get('Content-Disposition') || '')?.[1];
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await resposta.blob());
        link.download = nome || nomePadrao;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }

    async function exportar(botao, tarefa) {
        botao.disabled = true;
        showLoading('Gerando arquivo...');
        try {
            await tarefa();
        } catch (erro) {
            console.error(erro);
            showError('Não foi possível gerar o arquivo. Tente de novo.');
        } finally {
            botao.disabled = false;
            hideLoading();
        }
    }

    const campo = id => document.getElementById(id);
    const rotulo = id => (campo(id).value ? campo(id).selectedOptions[0].text.trim() : '');
    const dia = id => campo(id).value.split('-').reverse().join('/') || '—';
    const periodo = () => (campo('data_inicio').value || campo('data_fim').value ? `Período: ${dia('data_inicio')} a ${dia('data_fim')}` : '');

    campo('btn-abrir-pptx')?.addEventListener('click', () => {
        const partes = [
            periodo(),
            rotulo('status') && `Situação: ${rotulo('status')}`,
            rotulo('centro_custo') && `Centro de custo: ${rotulo('centro_custo')}`,
            rotulo('tipo_despesa') && `Tipo de despesa: ${rotulo('tipo_despesa')}`,
        ].filter(Boolean);
        campo('subtitulo_capa').value = partes.join(' | ') || 'Todos os pedidos';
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

    campo('btn-exportar-excel')?.addEventListener('click', e => exportar(e.currentTarget, () => {
        const filtros = Object.fromEntries(
            ['data_inicio', 'data_fim', 'status', 'centro_custo', 'tipo_despesa', 'id'].map(id => [id, campo(id).value])
        );
        return baixar(TELA.urlExportExcel, {
            filtros,
            filtros_label: {
                periodo: periodo(),
                status: rotulo('status'),
                centro_custo: rotulo('centro_custo'),
                tipo_despesa: rotulo('tipo_despesa'),
                id: filtros.id,
            },
            kpis: {
                total_geral_valor: TELA.totalGeralValor,
                total_geral_count: TELA.totalGeralCount,
                total_concluido: TELA.totalConcluido,
                count_concluido: TELA.countConcluido,
                total_em_processo: TELA.totalEmProcesso,
                count_em_processo: TELA.countEmProcesso,
                total_rejeitado: TELA.totalRejeitado,
                count_rejeitado: TELA.countRejeitado,
                taxa_aprovacao: TELA.taxaAprovacao,
                taxa_rejeicao: TELA.taxaRejeicao,
                taxa_em_processo: TELA.taxaEmProcesso,
            },
            insights: {
                area_mais_concluidos: TELA.areasOrdenadasConcluidos[0] || null,
                area_mais_rejeitados: TELA.areasOrdenadasRejeitados[0] || null,
                area_maior_taxa_rejeicao: TELA.areasOrdenadasTaxaRejeicao[0] || null,
            },
            areas: TELA.estatisticasPorArea,
            tipos: { labels: TELA.tiposLabels, valores: TELA.tiposValores },
            meses: {
                labels: TELA.mesesLabels,
                concluidos: TELA.mesesConcluidos,
                em_processo: TELA.mesesEmProcesso,
                rejeitados: TELA.mesesRejeitados,
            },
        }, 'dashboard_reembolsos.xlsx');
    }));

    // Gráficos. Verde, azul e vermelho são as cores das situações no resto da plataforma.
    if (typeof Chart === 'undefined') return;
    const COR = { concluido: '#2f855a', processo: '#3a74c0', rejeitado: '#c2453a' };
    const MARCA = getComputedStyle(document.documentElement).getPropertyValue('--marca').trim();
    const TIPOS = ['#3a74c0', '#2f855a', '#d08a1d', '#7a5bb5', '#c2453a', '#2a9d9a', '#b0588f', '#7d8b99'];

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
    const tipos = TELA.tiposLabels.map((nome, i) => ({ nome, valor: TELA.tiposValores[i] || 0 })).sort((a, b) => b.valor - a.valor);
    const fatias = tipos.length > 8
        ? [...tipos.slice(0, 7), { nome: 'Outros', valor: tipos.slice(7).reduce((soma, t) => soma + t.valor, 0) }]
        : tipos;
    desenhar('tipoDespesaChart', 'doughnut', fatias.map(t => t.nome), [{ data: fatias.map(t => t.valor), backgroundColor: TIPOS }], {
        texto: c => ` ${reais(c.parsed)} (${parte(c)})`,
        opcoes: { cutout: '62%' },
    });

    desenhar('statusGeralChart', 'doughnut', ['Concluídos', 'Em processo', 'Rejeitados'], [{
        data: [TELA.countConcluido, TELA.countEmProcesso, TELA.countRejeitado],
        backgroundColor: [COR.concluido, COR.processo, COR.rejeitado],
    }], { texto: c => ` ${pedidos(c.parsed)} (${parte(c)})`, opcoes: { cutout: '62%' } });

    const serie = (label, data, cor) => ({ label, data, borderColor: cor, backgroundColor: cor, borderWidth: 2, tension: 0.25 });
    desenhar('evolucaoMensalChart', 'line', TELA.mesesLabels, [
        serie('Concluídos', TELA.mesesConcluidos, COR.concluido),
        serie('Em processo', TELA.mesesEmProcesso, COR.processo),
        serie('Rejeitados', TELA.mesesRejeitados, COR.rejeitado),
    ], { texto: c => ` ${c.dataset.label}: ${reais(c.parsed.y)}`, eixo: reaisCurto });

    const barras = (label, data, cor) => ({ label, data, backgroundColor: cor, borderRadius: 3, maxBarThickness: 26 });
    desenhar('comparacaoAreasChart', 'bar', TELA.areasLabels.slice(0, 15), [
        barras('Concluídos', TELA.areasConcluidos.slice(0, 15), COR.concluido),
        barras('Rejeitados', TELA.areasRejeitados.slice(0, 15), COR.rejeitado),
    ], { texto: c => ` ${c.dataset.label}: ${reais(c.parsed.y)}`, eixo: reaisCurto });

    // As dez maiores áreas em cada medida, em barras deitadas para o nome caber.
    function dezMaiores(id, itens, cor, texto, eixo) {
        const maiores = itens.filter(i => i.valor > 0).sort((a, b) => b.valor - a.valor).slice(0, 10);
        desenhar(id, 'bar', maiores.map(i => i.nome), [barras('', maiores.map(i => i.valor), cor)], {
            texto: c => ` ${texto(c.parsed.x)}`, eixo, opcoes: { indexAxis: 'y' },
        });
    }
    const areas = medida => TELA.estatisticasPorArea.map(a => ({ nome: a.centro_label, valor: a[medida] }));
    dezMaiores('taxaAprovacaoChart', areas('taxa_aprovacao'), COR.concluido, porcento, porcentoInteiro);
    dezMaiores('taxaRejeicaoChart', areas('taxa_rejeicao'), COR.rejeitado, porcento, porcentoInteiro);
    dezMaiores('valorTotalAreaChart', areas('total_geral'), MARCA, reais, reaisCurto);
    dezMaiores('valorTotalTipoDespesaChart', tipos, MARCA, reais, reaisCurto);
})();
