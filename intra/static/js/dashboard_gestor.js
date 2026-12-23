function abrirExportacaoPPTX() {
    var m = document.getElementById('modal-exportar-pptx');
    if (m) {
        m.style.display = 'flex';
        m.setAttribute('aria-hidden', 'false');
        try {
            var elDi = document.getElementById('data_inicio');
            var elDf = document.getElementById('data_fim');
            var elSt = document.getElementById('status');
            var elCc = document.getElementById('centro_custo');
            var elTd = document.getElementById('tipo_despesa');
            var di = (elDi && elDi.value) ? elDi.value : '';
            var df = (elDf && elDf.value) ? elDf.value : '';
            var status = (elSt && elSt.value) ? elSt.value : '';
            var cc = (elCc && elCc.value) ? elCc.value : '';
            var td = (elTd && elTd.value) ? elTd.value : '';
            var partes = [];
            if (di || df) partes.push('Período: ' + (di || '—') + ' a ' + (df || '—'));
            if (status) partes.push('Status: ' + status);
            if (cc) partes.push('Centro de Custo: ' + cc);
            if (td) partes.push('Tipo de Despesa: ' + td);
            var sub = document.getElementById('subtitulo_capa');
            if (sub) sub.value = (partes.length ? partes.join(' | ') : 'Dados atuais do dashboard');
        } catch(e) {}
    }
}
function fecharExportacaoPPTX(event) {
    if (event && event.target && event.currentTarget && event.target !== event.currentTarget) return;
    var m = document.getElementById('modal-exportar-pptx');
    if (m) {
        m.style.display = 'none';
        m.setAttribute('aria-hidden', 'true');
    }
}
function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}
function exportarPPTX() {
    const form = document.getElementById('form-exportar-pptx');
    if (!form) return;
    const selecionados = Array.from(form.querySelectorAll('input[name="chart"]:checked')).map(function(el){ return el.value; });
    if (selecionados.length === 0) {
        alert('Selecione ao menos um gráfico.');
        return;
    }
    const mapTitles = {
        tipoDespesaChart: 'Distribuição por Tipo de Despesa',
        statusGeralChart: 'Distribuição de Status Geral',
        evolucaoMensalChart: 'Evolução Mensal de Reembolsos',
        comparacaoAreasChart: 'Concluídos vs Rejeitados por Área',
        taxaAprovacaoChart: 'Taxa de Aprovação por Área',
        taxaRejeicaoChart: 'Taxa de Rejeição por Área',
        valorTotalAreaChart: 'Valor Total por Área',
        valorTotalTipoDespesaChart: 'Valor Total por Tipo de Despesa'
    };
    const chartsPayload = [];
    selecionados.forEach(function(id) {
        const canvas = document.getElementById(id);
        if (canvas && canvas.toDataURL) {
            chartsPayload.push({
                title: mapTitles[id] || id,
                image_data_url: canvas.toDataURL('image/png')
            });
        }
    });
    const payload = {
        titulo_capa: (document.getElementById('titulo_capa') && document.getElementById('titulo_capa').value) || 'Dashboard de Reembolsos',
        subtitulo_capa: (document.getElementById('subtitulo_capa') && document.getElementById('subtitulo_capa').value) || '',
        charts: chartsPayload
    };
    const csrftoken = getCookie('csrftoken') || '';
    fetch(TELA.urlExportPptx, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrftoken
        },
        body: JSON.stringify(payload)
    })
    .then(function(res) {
        if (!res.ok) return res.text().then(function(t){ throw new Error(t || 'Falha ao gerar PPTX'); });
        return res.blob();
    })
    .then(function(blob) {
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'dashboard_reembolsos.pptx';
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.URL.revokeObjectURL(url);
        fecharExportacaoPPTX();
    })
    .catch(function(err) {
        alert(err.message || 'Erro ao exportar PPTX');
    });
}
function rotuloSelect(id) {
    var el = document.getElementById(id);
    if (!el || !el.value) return '';
    if (el.tagName === 'SELECT' && el.selectedIndex >= 0) {
        return (el.options[el.selectedIndex].text || el.value).trim();
    }
    return el.value;
}
function exportarExcel() {
    var btn = document.getElementById('btn-exportar-excel');
    if (btn) {
        btn.disabled = true;
        btn.textContent = '⏳ Gerando Excel...';
    }
    var elDi = document.getElementById('data_inicio');
    var elDf = document.getElementById('data_fim');
    var di = (elDi && elDi.value) ? elDi.value : '';
    var df = (elDf && elDf.value) ? elDf.value : '';
    var periodo = (di || df) ? ('Período: ' + (di || '—') + ' a ' + (df || '—')) : '';
    var payload = {
        filtros: {
            data_inicio: di,
            data_fim: df,
            status: (document.getElementById('status') && document.getElementById('status').value) || '',
            centro_custo: (document.getElementById('centro_custo') && document.getElementById('centro_custo').value) || '',
            tipo_despesa: (document.getElementById('tipo_despesa') && document.getElementById('tipo_despesa').value) || '',
            id: (document.getElementById('id') && document.getElementById('id').value) || ''
        },
        filtros_label: {
            periodo: periodo,
            status: rotuloSelect('status'),
            centro_custo: rotuloSelect('centro_custo'),
            tipo_despesa: rotuloSelect('tipo_despesa'),
            id: (document.getElementById('id') && document.getElementById('id').value) || ''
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
            taxa_em_processo: TELA.taxaEmProcesso
        },
        insights: {
            area_mais_concluidos: (typeof areasOrdenadasConcluidos !== 'undefined' && areasOrdenadasConcluidos[0]) ? areasOrdenadasConcluidos[0] : null,
            area_mais_rejeitados: (typeof areasOrdenadasRejeitados !== 'undefined' && areasOrdenadasRejeitados[0]) ? areasOrdenadasRejeitados[0] : null,
            area_maior_taxa_rejeicao: (typeof areasOrdenadasTaxaRejeicao !== 'undefined' && areasOrdenadasTaxaRejeicao[0]) ? areasOrdenadasTaxaRejeicao[0] : null
        },
        areas: (typeof estatisticasPorArea !== 'undefined') ? estatisticasPorArea : [],
        tipos: {
            labels: (typeof tiposLabels !== 'undefined') ? tiposLabels : [],
            valores: (typeof tiposValores !== 'undefined') ? tiposValores : []
        },
        meses: {
            labels: (typeof mesesLabels !== 'undefined') ? mesesLabels : [],
            concluidos: (typeof mesesConcluidos !== 'undefined') ? mesesConcluidos : [],
            em_processo: (typeof mesesEmProcesso !== 'undefined') ? mesesEmProcesso : [],
            rejeitados: (typeof mesesRejeitados !== 'undefined') ? mesesRejeitados : []
        }
    };
    var csrftoken = getCookie('csrftoken') || '';
    fetch(TELA.urlExportExcel, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrftoken
        },
        body: JSON.stringify(payload)
    })
    .then(function(res) {
        if (!res.ok) return res.text().then(function(t){ throw new Error(t || 'Falha ao gerar Excel'); });
        var disposition = res.headers.get('Content-Disposition') || '';
        var match = /filename="?([^"]+)"?/.exec(disposition);
        var filename = (match && match[1]) ? match[1] : 'dashboard_reembolsos.xlsx';
        return res.blob().then(function(blob) { return { blob: blob, filename: filename }; });
    })
    .then(function(result) {
        var url = window.URL.createObjectURL(result.blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = result.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.URL.revokeObjectURL(url);
    })
    .catch(function(err) {
        alert(err.message || 'Erro ao exportar Excel');
    })
    .finally(function() {
        if (btn) {
            btn.disabled = false;
            btn.textContent = '📊 Exportar Excel';
        }
    });
}
// Dados dos gráficos
const tiposLabels = TELA.tiposLabels;
const tiposValores = TELA.tiposValores;
const areasLabels = TELA.areasLabels;
const areasConcluidos = TELA.areasConcluidos;

// Dados das tabelas ordenadas
const areasOrdenadasConcluidos = TELA.areasOrdenadasConcluidos;
const areasOrdenadasRejeitados = TELA.areasOrdenadasRejeitados;
const areasOrdenadasTaxaRejeicao = TELA.areasOrdenadasTaxaRejeicao;

// Função auxiliar para formatação de moeda
function formatCurrency(value) {
    return 'R$ ' + parseFloat(value).toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');
}

// Função para exibir modal de erro
function mostrarErroValidacao(mensagem) {
    var modalErro = document.getElementById('modal-erro-validacao');
    var conteudoErro = document.querySelector('#erro-validacao-content p');
    if (modalErro && conteudoErro) {
        conteudoErro.textContent = mensagem;
        modalErro.style.display = 'flex';
        modalErro.setAttribute('aria-hidden', 'false');
    }
}

// Função para fechar modal de erro
function closeErroValidacao(event) {
    if (event) {
        event.stopPropagation();
        if (event.target !== event.currentTarget) {
            return;
        }
    }
    const modal = document.getElementById('modal-erro-validacao');
    if (modal) {
        modal.style.display = 'none';
        modal.setAttribute('aria-hidden', 'true');
    }
}

// Função para validar filtros do dashboard
function validarFiltrosDashboard(form) {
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

    // Permitir o submit normal do formulário
    return true;
}

// Configurar data máxima (hoje) para os campos de data
var hoje = new Date().toISOString().split('T')[0]; // Formato YYYY-MM-DD
var dataInicioInput = document.getElementById('data_inicio');
var dataFimInput = document.getElementById('data_fim');

if (dataInicioInput) {
    dataInicioInput.setAttribute('max', hoje);
}

if (dataFimInput) {
    dataFimInput.setAttribute('max', hoje);
}

// Funções para controlar o modal
function openTableModal(tableType) {
    const modal = document.getElementById('tableModal');
    const modalTitle = document.getElementById('modalTitle');
    const modalBody = document.getElementById('modalBody');

    let title = '';
    let data = [];
    let tableHTML = '';

    switch(tableType) {
        case 'concluidos':
            title = '🏆 Áreas com Mais Concluídos';
            data = areasOrdenadasConcluidos.filter(area => area.concluido_count > 0);
            tableHTML = `
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Área</th>
                            <th>Quantidade</th>
                            <th>Valor Total</th>
                            <th>Taxa de Aprovação</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.map(area => `
                            <tr>
                                <td><strong>${escapeHtml(area.centro_label || '-')}</strong></td>
                                <td><span class="badge-status concluido">${area.concluido_count || 0}</span></td>
                                <td><strong>${formatCurrency(area.concluido_total || 0)}</strong></td>
                                <td><span class="stat-badge concluido">${(area.taxa_aprovacao || 0).toFixed(1)}%</span></td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
            break;
        case 'rejeitados':
            title = '⚠️ Áreas com Mais Rejeitados';
            data = areasOrdenadasRejeitados.filter(area => area.rejeitado_count > 0);
            tableHTML = `
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Área</th>
                            <th>Quantidade</th>
                            <th>Valor Total</th>
                            <th>Taxa de Rejeição</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.map(area => `
                            <tr>
                                <td><strong>${escapeHtml(area.centro_label || '-')}</strong></td>
                                <td><span class="badge-status rejeitado">${area.rejeitado_count || 0}</span></td>
                                <td><strong>${formatCurrency(area.rejeitado_total || 0)}</strong></td>
                                <td><span class="stat-badge rejeitado">${(area.taxa_rejeicao || 0).toFixed(1)}%</span></td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
            break;
        case 'taxa_rejeicao':
            title = '📊 Taxa de Rejeição por Área (Ranking)';
            data = areasOrdenadasTaxaRejeicao.filter(area => area.count_geral > 0);
            tableHTML = `
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Ranking</th>
                            <th>Área</th>
                            <th>Total de Reembolsos</th>
                            <th>Concluídos</th>
                            <th>Rejeitados</th>
                            <th>Em Processo</th>
                            <th>Taxa de Rejeição</th>
                            <th>Taxa de Aprovação</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.map((area, index) => `
                            <tr>
                                <td><strong>#${index + 1}</strong></td>
                                <td><strong>${escapeHtml(area.centro_label || '-')}</strong></td>
                                <td>${area.count_geral || 0}</td>
                                <td>
                                    <span class="badge-status concluido">${area.concluido_count || 0}</span>
                                    <br><small style="color: #7f8c8d;">${formatCurrency(area.concluido_total || 0)}</small>
                                </td>
                                <td>
                                    <span class="badge-status rejeitado">${area.rejeitado_count || 0}</span>
                                    <br><small style="color: #7f8c8d;">${formatCurrency(area.rejeitado_total || 0)}</small>
                                </td>
                                <td>
                                    <span class="badge-status em-processo">${area.em_processo_count || 0}</span>
                                    <br><small style="color: #7f8c8d;">${formatCurrency(area.em_processo_total || 0)}</small>
                                </td>
                                <td><span class="stat-badge rejeitado">${(area.taxa_rejeicao || 0).toFixed(1)}%</span></td>
                                <td><span class="stat-badge concluido">${(area.taxa_aprovacao || 0).toFixed(1)}%</span></td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
            break;
    }

    if (data.length === 0) {
        tableHTML = '<div class="no-data">Nenhum dado disponível</div>';
    }

    modalTitle.textContent = title;
    modalBody.innerHTML = tableHTML;
    modal.classList.add('active');
    document.body.style.overflow = 'hidden';
}

function closeTableModal(event) {
    if (event && event.target !== event.currentTarget) {
        return;
    }
    const modal = document.getElementById('tableModal');
    modal.classList.remove('active');
    document.body.style.overflow = '';
}

// Fechar modal com tecla ESC
document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape') {
        const modal = document.getElementById('tableModal');
        if (modal && modal.classList.contains('active')) {
            closeTableModal();
        }
    }
});

const areasRejeitados = TELA.areasRejeitados;
const areasEmProcesso = TELA.areasEmProcesso;
const mesesLabels = TELA.mesesLabels;
const mesesConcluidos = TELA.mesesConcluidos;
const mesesRejeitados = TELA.mesesRejeitados;
const mesesEmProcesso = TELA.mesesEmProcesso;

// Dados de status geral (usando contagens para porcentagens corretas)
const statusGeralData = {
    concluidos: TELA.countConcluido,
    emProcesso: TELA.countEmProcesso,
    rejeitados: TELA.countRejeitado
};

// Dados para gráficos de área
const estatisticasPorArea = TELA.estatisticasPorArea;

// Configuração do Chart.js com cores do site
Chart.defaults.font.family = "'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif";
Chart.defaults.font.size = 13;
Chart.defaults.color = '#2c3e50';
Chart.defaults.plugins.legend.display = true;
Chart.defaults.plugins.legend.labels.usePointStyle = true;
Chart.defaults.plugins.legend.labels.padding = 15;
Chart.defaults.plugins.legend.labels.font = { size: 12, weight: '600' };

// Função para formatar valores em R$
function formatCurrency(value) {
    return 'R$ ' + value.toLocaleString('pt-BR', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

// Cores diferenciadas e vibrantes para o gráfico de tipo de despesa
const tipoDespesaColors = [
    'rgba(52, 73, 94, 0.9)',      // Azul escuro principal
    'rgba(56, 161, 105, 0.9)',    // Verde
    'rgba(49, 130, 206, 0.9)',    // Azul claro
    'rgba(229, 62, 62, 0.9)',     // Vermelho
    'rgba(245, 158, 11, 0.9)',    // Laranja
    'rgba(139, 92, 246, 0.9)',    // Roxo
    'rgba(236, 72, 153, 0.9)',    // Rosa
    'rgba(14, 165, 233, 0.9)',    // Azul ciano
    'rgba(34, 197, 94, 0.9)',     // Verde claro
    'rgba(251, 146, 60, 0.9)',    // Laranja claro
    'rgba(168, 85, 247, 0.9)',    // Roxo claro
    'rgba(244, 63, 94, 0.9)',     // Vermelho rosa
];

// Cores para status
const statusColors = {
    concluido: {
        bg: 'rgba(56, 161, 105, 0.8)',
        border: 'rgba(56, 161, 105, 1)',
        light: 'rgba(56, 161, 105, 0.2)'
    },
    emProcesso: {
        bg: 'rgba(49, 130, 206, 0.8)',
        border: 'rgba(49, 130, 206, 1)',
        light: 'rgba(49, 130, 206, 0.2)'
    },
    rejeitado: {
        bg: 'rgba(229, 62, 62, 0.8)',
        border: 'rgba(229, 62, 62, 1)',
        light: 'rgba(229, 62, 62, 0.2)'
    }
};

// Gráfico de Donut - Distribuição por Tipo de Despesa (com cores diferenciadas)
const tipoDespesaCtx = document.getElementById('tipoDespesaChart');
if (tipoDespesaCtx && tiposLabels.length > 0) {
    new Chart(tipoDespesaCtx, {
        type: 'doughnut',
        data: {
            labels: tiposLabels,
            datasets: [{
                data: tiposValores,
                backgroundColor: tipoDespesaColors.slice(0, tiposLabels.length),
                borderColor: '#ffffff',
                borderWidth: 3,
                hoverOffset: 12,
                hoverBorderWidth: 4
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            cutout: '65%',
            plugins: {
                legend: {
                    position: 'right',
                    labels: {
                        font: { size: 12, weight: '500' },
                        padding: 15,
                        usePointStyle: true,
                        color: '#2c3e50',
                        boxWidth: 12,
                        boxHeight: 12
                    }
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    borderColor: '#34495e',
                    borderWidth: 1,
                    callbacks: {
                        label: function(context) {
                            const label = context.label || '';
                            const value = context.parsed || 0;
                            const total = context.dataset.data.reduce((a, b) => a + b, 0);
                            const percentage = ((value / total) * 100).toFixed(1);
                            return label + ': ' + formatCurrency(value) + ' (' + percentage + '%)';
                        }
                    }
                }
            },
            animation: {
                animateRotate: true,
                animateScale: true,
                duration: 1000
            }
        }
    });
}

// Gráfico de Pizza - Distribuição de Status Geral
const statusGeralCtx = document.getElementById('statusGeralChart');
if (statusGeralCtx && (statusGeralData.concluidos > 0 || statusGeralData.emProcesso > 0 || statusGeralData.rejeitados > 0)) {
    new Chart(statusGeralCtx, {
        type: 'pie',
        data: {
            labels: ['Concluídos', 'Em Processo', 'Rejeitados'],
            datasets: [{
                data: [statusGeralData.concluidos, statusGeralData.emProcesso, statusGeralData.rejeitados],
                backgroundColor: [
                    statusColors.concluido.bg,
                    statusColors.emProcesso.bg,
                    statusColors.rejeitado.bg
                ],
                borderColor: [
                    statusColors.concluido.border,
                    statusColors.emProcesso.border,
                    statusColors.rejeitado.border
                ],
                borderWidth: 3,
                hoverOffset: 10
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'right',
                    labels: {
                        font: { size: 12, weight: '500' },
                        padding: 15,
                        usePointStyle: true,
                        color: '#2c3e50'
                    }
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            const label = context.label || '';
                            const value = context.parsed || 0;
                            const total = context.dataset.data.reduce((a, b) => a + b, 0);
                            const percentage = ((value / total) * 100).toFixed(1);
                            return label + ': ' + value + ' reembolso' + (value !== 1 ? 's' : '') + ' (' + percentage + '%)';
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Linha - Evolução Mensal
const evolucaoMensalCtx = document.getElementById('evolucaoMensalChart');
if (evolucaoMensalCtx && mesesLabels.length > 0) {
    new Chart(evolucaoMensalCtx, {
        type: 'line',
        data: {
            labels: mesesLabels,
            datasets: [
                {
                    label: 'Concluídos',
                    data: mesesConcluidos,
                    borderColor: statusColors.concluido.border,
                    backgroundColor: statusColors.concluido.light,
                    borderWidth: 3,
                    fill: true,
                    tension: 0.4,
                    pointRadius: 5,
                    pointHoverRadius: 7,
                    pointBackgroundColor: statusColors.concluido.border,
                    pointBorderColor: '#ffffff',
                    pointBorderWidth: 2
                },
                {
                    label: 'Em Processo',
                    data: mesesEmProcesso,
                    borderColor: statusColors.emProcesso.border,
                    backgroundColor: statusColors.emProcesso.light,
                    borderWidth: 3,
                    fill: true,
                    tension: 0.4,
                    pointRadius: 5,
                    pointHoverRadius: 7,
                    pointBackgroundColor: statusColors.emProcesso.border,
                    pointBorderColor: '#ffffff',
                    pointBorderWidth: 2
                },
                {
                    label: 'Rejeitados',
                    data: mesesRejeitados,
                    borderColor: statusColors.rejeitado.border,
                    backgroundColor: statusColors.rejeitado.light,
                    borderWidth: 3,
                    fill: true,
                    tension: 0.4,
                    pointRadius: 5,
                    pointHoverRadius: 7,
                    pointBackgroundColor: statusColors.rejeitado.border,
                    pointBorderColor: '#ffffff',
                    pointBorderWidth: 2
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'top',
                    labels: {
                        font: { size: 13, weight: '600' },
                        padding: 20
                    }
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return context.dataset.label + ': ' + formatCurrency(context.parsed.y);
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: { font: { size: 12, weight: '500' } }
                },
                y: {
                    beginAtZero: true,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return formatCurrency(value);
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Barras - Comparação por Área
const comparacaoAreasCtx = document.getElementById('comparacaoAreasChart');
if (comparacaoAreasCtx && areasLabels.length > 0) {
    // Limitar a 15 áreas para melhor visualização
    const maxAreas = 15;
    const labelsLimit = areasLabels.slice(0, maxAreas);
    const concluidosLimit = areasConcluidos.slice(0, maxAreas);
    const rejeitadosLimit = areasRejeitados.slice(0, maxAreas);

    new Chart(comparacaoAreasCtx, {
        type: 'bar',
        data: {
            labels: labelsLimit,
            datasets: [
                {
                    label: 'Concluídos',
                    data: concluidosLimit,
                    backgroundColor: statusColors.concluido.bg,
                    borderColor: statusColors.concluido.border,
                    borderWidth: 2,
                    borderRadius: 6
                },
                {
                    label: 'Rejeitados',
                    data: rejeitadosLimit,
                    backgroundColor: statusColors.rejeitado.bg,
                    borderColor: statusColors.rejeitado.border,
                    borderWidth: 2,
                    borderRadius: 6
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'top',
                    labels: {
                        font: { size: 13, weight: '600' },
                        padding: 20
                    }
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return context.dataset.label + ': ' + formatCurrency(context.parsed.y);
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: {
                        font: { size: 11, weight: '500' },
                        maxRotation: 45,
                        minRotation: 45
                    }
                },
                y: {
                    beginAtZero: true,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return formatCurrency(value);
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Barras - Taxa de Aprovação por Área
const taxaAprovacaoCtx = document.getElementById('taxaAprovacaoChart');
if (taxaAprovacaoCtx && estatisticasPorArea.length > 0) {
    // Ordenar por taxa de aprovação e pegar top 10
    const sortedByTaxa = [...estatisticasPorArea]
        .filter(a => a.count_geral > 0)
        .sort((a, b) => b.taxa_aprovacao - a.taxa_aprovacao)
        .slice(0, 10);
    const taxaLabels = sortedByTaxa.map(a => a.centro_label);
    const taxaValores = sortedByTaxa.map(a => a.taxa_aprovacao);

    new Chart(taxaAprovacaoCtx, {
        type: 'bar',
        data: {
            labels: taxaLabels,
            datasets: [{
                label: 'Taxa de Aprovação (%)',
                data: taxaValores,
                backgroundColor: 'rgba(56, 161, 105, 0.8)',
                borderColor: 'rgba(56, 161, 105, 1)',
                borderWidth: 2,
                borderRadius: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    display: false
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return 'Taxa de Aprovação: ' + context.parsed.y.toFixed(1) + '%';
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: {
                        font: { size: 11, weight: '500' },
                        maxRotation: 45,
                        minRotation: 45
                    }
                },
                y: {
                    beginAtZero: true,
                    max: 100,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return value + '%';
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Barras - Taxa de Rejeição por Área
const taxaRejeicaoCtx = document.getElementById('taxaRejeicaoChart');
if (taxaRejeicaoCtx && estatisticasPorArea.length > 0) {
    // Ordenar por taxa de rejeição e pegar top 10
    const sortedByTaxaRejeicao = [...estatisticasPorArea]
        .filter(a => a.count_geral > 0)
        .sort((a, b) => b.taxa_rejeicao - a.taxa_rejeicao)
        .slice(0, 10);
    const taxaLabelsRejeicao = sortedByTaxaRejeicao.map(a => a.centro_label);
    const taxaValoresRejeicao = sortedByTaxaRejeicao.map(a => a.taxa_rejeicao);

    new Chart(taxaRejeicaoCtx, {
        type: 'bar',
        data: {
            labels: taxaLabelsRejeicao,
            datasets: [{
                label: 'Taxa de Rejeição (%)',
                data: taxaValoresRejeicao,
                backgroundColor: 'rgba(229, 62, 62, 0.8)',
                borderColor: 'rgba(229, 62, 62, 1)',
                borderWidth: 2,
                borderRadius: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    display: false
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return 'Taxa de Rejeição: ' + context.parsed.y.toFixed(1) + '%';
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: {
                        font: { size: 11, weight: '500' },
                        maxRotation: 45,
                        minRotation: 45
                    }
                },
                y: {
                    beginAtZero: true,
                    max: 100,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return value + '%';
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Barras - Valor Total por Área
const valorTotalAreaCtx = document.getElementById('valorTotalAreaChart');
if (valorTotalAreaCtx && estatisticasPorArea.length > 0) {
    // Ordenar por valor total e pegar top 10
    const sortedByValor = [...estatisticasPorArea]
        .filter(a => a.total_geral > 0)
        .sort((a, b) => b.total_geral - a.total_geral)
        .slice(0, 10);
    const valorLabels = sortedByValor.map(a => a.centro_label);
    const valorValores = sortedByValor.map(a => a.total_geral);

    new Chart(valorTotalAreaCtx, {
        type: 'bar',
        data: {
            labels: valorLabels,
            datasets: [{
                label: 'Valor Total (R$)',
                data: valorValores,
                backgroundColor: 'rgba(52, 73, 94, 0.8)',
                borderColor: 'rgba(52, 73, 94, 1)',
                borderWidth: 2,
                borderRadius: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    display: false
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return 'Valor Total: ' + formatCurrency(context.parsed.y);
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: {
                        font: { size: 11, weight: '500' },
                        maxRotation: 45,
                        minRotation: 45
                    }
                },
                y: {
                    beginAtZero: true,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return formatCurrency(value);
                        }
                    }
                }
            }
        }
    });
}

// Gráfico de Barras - Valor Total por Tipo de Despesa
const valorTotalTipoDespesaCtx = document.getElementById('valorTotalTipoDespesaChart');
if (valorTotalTipoDespesaCtx && tiposLabels.length > 0 && tiposValores.length > 0) {
    // Ordenar por valor e pegar top 10
    const tiposComValores = tiposLabels.map((label, index) => ({
        label: label,
        valor: tiposValores[index] || 0
    })).sort((a, b) => b.valor - a.valor).slice(0, 10);

    const tipoLabels = tiposComValores.map(t => t.label);
    const tipoValores = tiposComValores.map(t => t.valor);

    new Chart(valorTotalTipoDespesaCtx, {
        type: 'bar',
        data: {
            labels: tipoLabels,
            datasets: [{
                label: 'Valor Total (R$)',
                data: tipoValores,
                backgroundColor: tipoDespesaColors.slice(0, tipoLabels.length).map(color => color.replace('0.9', '0.8')),
                borderColor: tipoDespesaColors.slice(0, tipoLabels.length).map(color => color.replace('0.9', '1')),
                borderWidth: 2,
                borderRadius: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    display: false
                },
                tooltip: {
                    backgroundColor: 'rgba(52, 73, 94, 0.95)',
                    padding: 15,
                    titleFont: { size: 14, weight: '600' },
                    bodyFont: { size: 13 },
                    titleColor: '#ffffff',
                    bodyColor: '#ffffff',
                    callbacks: {
                        label: function(context) {
                            return 'Valor Total: ' + formatCurrency(context.parsed.y);
                        }
                    }
                }
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: {
                        font: { size: 11, weight: '500' },
                        maxRotation: 45,
                        minRotation: 45
                    }
                },
                y: {
                    beginAtZero: true,
                    grid: { color: 'rgba(0, 0, 0, 0.05)' },
                    ticks: {
                        font: { size: 12, weight: '500' },
                        callback: function(value) {
                            return formatCurrency(value);
                        }
                    }
                }
            }
        }
    });
}

// Variável global para armazenar o statusType atual e página atual
let currentStatusType = null;
let currentPage = 1;

// Funções para modal de solicitações
function openSolicitacoesModal(statusType, page = 1) {
    const modal = document.getElementById('solicitacoesModal');
    const modalTitle = document.getElementById('solicitacoesModalTitle');
    const modalBody = document.getElementById('solicitacoesModalBody');

    currentStatusType = statusType;
    currentPage = page;

    // Títulos por tipo
    const titles = {
        'total': '📈 Total Geral de Solicitações',
        'concluidos': '✅ Solicitações Concluídas',
        'em_processo': '⏳ Solicitações em Processo',
        'rejeitados': '❌ Solicitações Rejeitadas'
    };

    modalTitle.textContent = titles[statusType] || 'Solicitações';
    modalBody.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando solicitações...</p>';
    modal.classList.add('active');
    document.body.style.overflow = 'hidden';

    // Capturar filtros atuais da URL
    const urlParams = new URLSearchParams(window.location.search);
    const params = new URLSearchParams();
    params.append('status_type', statusType);
    params.append('page', page);

    // Adicionar filtros se existirem
    if (urlParams.get('data_inicio')) params.append('data_inicio', urlParams.get('data_inicio'));
    if (urlParams.get('data_fim')) params.append('data_fim', urlParams.get('data_fim'));
    if (urlParams.get('centro_custo')) params.append('centro_custo', urlParams.get('centro_custo'));
    if (urlParams.get('tipo_despesa')) params.append('tipo_despesa', urlParams.get('tipo_despesa'));
    if (urlParams.get('id')) params.append('id', urlParams.get('id'));

    // Buscar dados via AJAX
    fetch(TELA.urlSolicitacoesJson + '?' + params.toString())
        .then(response => response.json())
        .then(data => {
            if (data.error) {
                modalBody.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">' + escapeHtml(data.error) + '</p>';
                return;
            }

            if (!data.solicitacoes || data.solicitacoes.length === 0) {
                modalBody.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Nenhuma solicitação encontrada.</p>';
                return;
            }

            // Renderizar tabela
            let tableHTML = '<div style="overflow-x: auto;">';
            tableHTML += '<table class="tabela-reembolsos">';
            tableHTML += '<thead><tr>';

            // Definir colunas baseado no tipo
            if (statusType === 'concluidos') {
                tableHTML += '<th>Ver Solicitação</th>';
                tableHTML += '<th>ID</th>';
                tableHTML += '<th>Solicitante</th>';
                tableHTML += '<th>Data de Conclusão</th>';
                tableHTML += '<th>Centro de custo</th>';
                tableHTML += '<th class="valor">Valor total</th>';
                tableHTML += '<th>Status</th>';
                tableHTML += '<th>Status do contrato</th>';
            } else if (statusType === 'rejeitados') {
                tableHTML += '<th>Ver Solicitação</th>';
                tableHTML += '<th>ID</th>';
                tableHTML += '<th>Solicitante</th>';
                tableHTML += '<th>Data de Rejeição</th>';
                tableHTML += '<th>Centro de custo</th>';
                tableHTML += '<th class="valor">Valor total</th>';
                tableHTML += '<th>Status</th>';
                tableHTML += '<th>Status do contrato</th>';
            } else if (statusType === 'em_processo') {
                tableHTML += '<th>Ver Solicitação</th>';
                tableHTML += '<th>ID</th>';
                tableHTML += '<th>Solicitante</th>';
                tableHTML += '<th>Data de Criação</th>';
                tableHTML += '<th>Centro de custo</th>';
                tableHTML += '<th class="valor">Valor total</th>';
                tableHTML += '<th>Status</th>';
                tableHTML += '<th>Status do contrato</th>';
            } else { // total
                tableHTML += '<th>Ver Solicitação</th>';
                tableHTML += '<th>ID</th>';
                tableHTML += '<th>Solicitante</th>';
                tableHTML += '<th>Data de Criação</th>';
                tableHTML += '<th>Centro de custo</th>';
                tableHTML += '<th class="valor">Valor total</th>';
                tableHTML += '<th>Status</th>';
                tableHTML += '<th>Status do contrato</th>';
            }

            tableHTML += '</tr></thead>';
            tableHTML += '<tbody>';

            data.solicitacoes.forEach(function(sol) {
                tableHTML += '<tr>';
                tableHTML += '<td class="acoes">';
                tableHTML += '<button type="button" class="btn-ver-solicitacao" data-pk="' + sol.pk + '">Ver</button>';
                tableHTML += '</td>';
                tableHTML += '<td><a href="#" class="id-clicavel" data-pk="' + sol.pk + '"><strong>#' + sol.pk + '</strong></a></td>';
                tableHTML += '<td><a href="#" class="solicitante-clicavel" data-pk="' + sol.pk + '">' + escapeHtml(sol.nome_solicitante || '—') + '</a></td>';
                tableHTML += '<td>' + escapeHtml(sol.data_exibicao || '—') + '</td>';
                tableHTML += '<td>' + escapeHtml(sol.centro_custo || '—') + '</td>';
                tableHTML += '<td class="valor">R$ ' + formatarValor(sol.valor_total || 0) + '</td>';

                // Status formatado (igual a ultimos_reembolsos_gestor)
                let statusHTML = formatarStatus(sol.status_descritivo || '');
                tableHTML += '<td>' + statusHTML + '</td>';
                tableHTML += '<td class="acoes">';
                tableHTML += '<a href="/reembolso/' + sol.pk + '/pdf/" class="btn-pdf" target="_blank" rel="noopener">Visualizar PDF</a>';
                tableHTML += '</td>';
                tableHTML += '</tr>';
            });

            tableHTML += '</tbody>';
            tableHTML += '</table>';
            tableHTML += '</div>';

            // Adicionar paginação
            if (data.num_pages > 1) {
                tableHTML += '<div style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 2px solid #e1e8ed; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 1rem;">';
                tableHTML += '<div style="color: #7f8c8d; font-size: 0.9rem;">';
                tableHTML += 'Mostrando ' + ((data.page - 1) * 10 + 1) + ' a ' + Math.min(data.page * 10, data.total) + ' de ' + data.total + ' solicitação' + (data.total !== 1 ? 'ões' : '');
                tableHTML += '</div>';
                tableHTML += '<div style="display: flex; gap: 0.5rem; flex-wrap: wrap;">';

                // Primeira página
                if (data.has_previous) {
                    tableHTML += '<button onclick="openSolicitacoesModal(\'' + statusType + '\', 1)" style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #ffffff; color: #34495e; border-radius: 4px; cursor: pointer; font-weight: 600; transition: all 0.2s;">« Primeira</button>';
                    tableHTML += '<button onclick="openSolicitacoesModal(\'' + statusType + '\', ' + data.previous_page_number + ')" style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #ffffff; color: #34495e; border-radius: 4px; cursor: pointer; font-weight: 600; transition: all 0.2s;">‹ Anterior</button>';
                } else {
                    tableHTML += '<button disabled style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #f5f7fa; color: #95a5a6; border-radius: 4px; cursor: not-allowed; font-weight: 600;">« Primeira</button>';
                    tableHTML += '<button disabled style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #f5f7fa; color: #95a5a6; border-radius: 4px; cursor: not-allowed; font-weight: 600;">‹ Anterior</button>';
                }

                // Página atual
                tableHTML += '<span style="padding: 0.5rem 1rem; background: #34495e; color: #ffffff; border-radius: 4px; font-weight: 600;">Página ' + data.page + ' de ' + data.num_pages + '</span>';

                // Próxima página
                if (data.has_next) {
                    tableHTML += '<button onclick="openSolicitacoesModal(\'' + statusType + '\', ' + data.next_page_number + ')" style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #ffffff; color: #34495e; border-radius: 4px; cursor: pointer; font-weight: 600; transition: all 0.2s;">Próxima ›</button>';
                    tableHTML += '<button onclick="openSolicitacoesModal(\'' + statusType + '\', ' + data.num_pages + ')" style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #ffffff; color: #34495e; border-radius: 4px; cursor: pointer; font-weight: 600; transition: all 0.2s;">Última »</button>';
                } else {
                    tableHTML += '<button disabled style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #f5f7fa; color: #95a5a6; border-radius: 4px; cursor: not-allowed; font-weight: 600;">Próxima ›</button>';
                    tableHTML += '<button disabled style="padding: 0.5rem 1rem; border: 1px solid #e1e8ed; background: #f5f7fa; color: #95a5a6; border-radius: 4px; cursor: not-allowed; font-weight: 600;">Última »</button>';
                }

                tableHTML += '</div>';
                tableHTML += '</div>';
            }

            modalBody.innerHTML = tableHTML;

            // Adicionar event listeners aos botões criados dinamicamente
            attachSolicitacaoListeners();
        })
        .catch(error => {
            console.error('Erro ao carregar solicitações:', error);
            modalBody.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar solicitações. Tente novamente.</p>';
        });
}

function closeSolicitacoesModal(event) {
    if (event && event.target !== event.currentTarget) {
        return;
    }
    const modal = document.getElementById('solicitacoesModal');
    modal.classList.remove('active');
    document.body.style.overflow = '';
}

// Função auxiliar para formatar valores
function formatarValor(valor) {
    return parseFloat(valor || 0).toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');
}

// Função para formatar status (igual a ultimos_reembolsos_gestor)
function formatarStatus(statusDescritivo) {
    if (!statusDescritivo) return '<span class="status-em-processo">—</span>';

    let statusClass = '';
    let statusText = '';

    if (statusDescritivo === 'aguardando_gestor') {
        statusText = 'Aguardando aprovação de gestor';
        statusClass = 'status-aguardando-gestor';
    } else if (statusDescritivo === 'aguardando_gestor_admin') {
        statusText = 'Aguardando aprovação de gestor administrativo';
        statusClass = 'status-aguardando-gestor-admin';
    } else if (statusDescritivo === 'aprovado' || statusDescritivo === 'aguardando_pagamento') {
        statusText = 'Aprovado - Aguardando pagamento';
        statusClass = 'status-aguardando-pagamento';
    } else if (statusDescritivo === 'pagamento_agendado') {
        statusText = 'Solicitação aprovada - Pagamento agendado';
        statusClass = 'status-aguardando-pagamento';
    } else if (statusDescritivo === 'pago_aguardando_assinaturas') {
        statusText = 'Pago - Aguardando assinaturas';
        statusClass = 'status-pago-aguardando-assinaturas';
    } else if (statusDescritivo === 'rejeitado_gestor') {
        statusText = 'Rejeitado pelo gestor';
        statusClass = 'status-rejeitado-gestor';
    } else if (statusDescritivo === 'rejeitado_gestor_admin') {
        statusText = 'Rejeitado pelo gestor administrativo';
        statusClass = 'status-rejeitado-gestor-admin';
    } else if (statusDescritivo === 'concluido') {
        statusText = 'Concluído';
        statusClass = 'status-concluido';
    } else {
        // Fallback: formatar o status_descritivo
        statusText = statusDescritivo.replace(/_/g, ' ').replace(/\b\w/g, function(l) { return l.toUpperCase(); });
        statusClass = 'status-em-processo';
    }

    return '<span class="' + statusClass + '">' + escapeHtml(statusText) + '</span>';
}

// Função para abrir detalhes da solicitação (reutilizada de ultimos_reembolsos_gestor)
function abrirDetalhesSolicitacao(pk) {
    const modalVerSolicitacao = document.getElementById('modal-ver-solicitacao');
    const solicitacaoContent = document.getElementById('solicitacao-content');

    if (!modalVerSolicitacao || !solicitacaoContent) {
        console.error('Modal de detalhes não encontrado');
        return;
    }

    solicitacaoContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
    modalVerSolicitacao.style.display = 'flex';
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

            // Itens de despesa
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

                    if (item.cod_despesa_com_descricao || item.cod_despesa) {
                        html += '<div style="margin-bottom: 0.75rem;"><strong style="color: #7f8c8d; font-size: 0.9rem;">Código no orçamento:</strong> ';
                        html += '<span style="color: #2c3e50;">' + escapeHtml(item.cod_despesa_com_descricao || item.cod_despesa || '—') + '</span></div>';
                    }

                    if (item.data_despesa) {
                        html += '<div style="margin-bottom: 0.75rem;"><strong style="color: #7f8c8d; font-size: 0.9rem;">Data da despesa:</strong> ';
                        html += '<span style="color: #2c3e50;">' + escapeHtml(item.data_despesa) + '</span></div>';
                    }

                    if (item.descricao) {
                        html += '<div style="margin-bottom: 0.75rem; width: 100%; min-width: 0; box-sizing: border-box;"><strong style="color: #7f8c8d; font-size: 0.9rem; display: block; margin-bottom: 0.25rem;">Descrição:</strong> ';
                        html += '<span style="color: #2c3e50; display: block; width: 100%; box-sizing: border-box; word-wrap: break-word; word-break: break-word; white-space: pre-wrap; overflow-wrap: anywhere; max-width: 100%;">' + escapeHtml(item.descricao) + '</span></div>';
                    }

                    if (item.anexo_url) {
                        html += '<div style="margin-top: 0.75rem; padding-top: 0.75rem; border-top: 1px solid #e1e8ed;">';
                        html += '<strong style="color: #7f8c8d; font-size: 0.9rem;">📎 Anexo:</strong> ';
                        html += '<a href="' + escapeHtml(item.anexo_url) + '" target="_blank" rel="noopener" style="color: #3498db; text-decoration: none; font-weight: 600;">';
                        html += escapeHtml(item.anexo_nome || 'Visualizar anexo') + '</a></div>';
                    }

                    html += '</div>';
                });
            } else {
                html += '<span>—</span>';
            }
            html += '</div></div>';

            html += '<div class="detalhe-solicitacao-item"><strong>Valor total</strong><span>R$ ' + formatarValor(data.valor_total) + '</span></div>';
            html += '<div class="detalhe-solicitacao-item"><strong>Nome do Gestor</strong><span>' + escapeHtml(data.nome_gestor || '—') + '</span></div>';

            // Forma de Pagamento (igual a ultimos_reembolsos_gestor)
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
                    if (data.transf_banco) {
                        // Mostrar o nome do banco (já está salvo, não precisa verificar se é "Outro")
                        html += '<span style="display: block; margin-bottom: 0.25rem;">Banco: ' + escapeHtml(data.transf_banco) + '</span>';
                    }
                    // Se for Carteira Digital, mostrar os dados da carteira digital
                    if (data.transf_banco === 'Carteira Digital') {
                        if (data.transf_conta_numero) {
                            html += '<span style="display: block; margin-bottom: 0.25rem;">Chave (E-mail, CPF ou Telefone): ' + escapeHtml(data.transf_conta_numero) + '</span>';
                        }
                    } else {
                        // Para banco tradicional, mostrar agência, tipo de conta e número
                        if (data.transf_agencia) html += '<span style="display: block; margin-bottom: 0.25rem;">Agência: ' + escapeHtml(data.transf_agencia) + '</span>';
                        if (data.transf_conta_tipo) {
                            var tipoConta = data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança';
                            html += '<span style="display: block; margin-bottom: 0.25rem;">Tipo de Conta: ' + tipoConta + '</span>';
                        }
                        if (data.transf_conta_numero) html += '<span style="display: block;">Conta: ' + escapeHtml(data.transf_conta_numero) + '</span>';
                    }
                    if (data.transf_cpf) html += '<span style="display: block;">CPF/CNPJ: ' + escapeHtml(data.transf_cpf) + '</span>';
                    html += '</div>';
                }
                html += '</div>';
            }

            html += '</div>';

            solicitacaoContent.innerHTML = html;
        })
        .catch(function() {
            solicitacaoContent.innerHTML = '<p style="text-align: center; color: #c53030; padding: 2rem;">Erro ao carregar dados.</p>';
        });
}

function closeDetalhesSolicitacao(event) {
    if (event && event.target !== event.currentTarget) {
        return;
    }
    const modal = document.getElementById('modal-ver-solicitacao');
    if (modal) {
        modal.style.display = 'none';
        modal.setAttribute('aria-hidden', 'true');
    }
}

// Função para mostrar dados do solicitante
function mostrarDadosSolicitante(pk) {
    const modalDadosSolicitante = document.getElementById('modal-dados-solicitante');
    const dadosSolicitanteContent = document.getElementById('dados-solicitante-content');

    if (!modalDadosSolicitante || !dadosSolicitanteContent) {
        console.error('Modal de dados do solicitante não encontrado');
        return;
    }

    dadosSolicitanteContent.innerHTML = '<p style="text-align: center; color: #7f8c8d; padding: 2rem;">Carregando dados...</p>';
    modalDadosSolicitante.style.display = 'flex';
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
                    if (data.transf_banco) html += '<div class="detalhe-solicitacao-item"><strong>Banco</strong><span>' + escapeHtml(data.transf_banco) + '</span></div>';
                    if (data.transf_agencia) html += '<div class="detalhe-solicitacao-item"><strong>Agência</strong><span>' + escapeHtml(data.transf_agencia) + '</span></div>';
                    if (data.transf_conta_tipo) {
                        var tipoConta = data.transf_conta_tipo === 'CORRENTE' ? 'Conta Corrente' : 'Poupança';
                        html += '<div class="detalhe-solicitacao-item"><strong>Tipo de Conta</strong><span>' + tipoConta + '</span></div>';
                    }
                    if (data.transf_conta_numero) html += '<div class="detalhe-solicitacao-item"><strong>Conta</strong><span>' + escapeHtml(data.transf_conta_numero) + '</span></div>';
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

function closeDadosSolicitante(event) {
    if (event && event.target !== event.currentTarget) {
        return;
    }
    const modal = document.getElementById('modal-dados-solicitante');
    if (modal) {
        modal.style.display = 'none';
        modal.setAttribute('aria-hidden', 'true');
    }
}

// Função para anexar listeners aos botões de solicitação (usando event delegation)
function attachSolicitacaoListeners() {
    // Usar event delegation para garantir que funcione mesmo com elementos dinâmicos
    const modalBody = document.getElementById('solicitacoesModalBody');
    if (modalBody) {
        // Remover listeners antigos e adicionar novos
        modalBody.addEventListener('click', function(e) {
            if (e.target && e.target.classList.contains('btn-ver-solicitacao')) {
                const pk = e.target.getAttribute('data-pk');
                if (pk) {
                    abrirDetalhesSolicitacao(pk);
                }
            } else if (e.target && (e.target.classList.contains('id-clicavel') || e.target.closest('.id-clicavel'))) {
                e.preventDefault();
                const link = e.target.classList.contains('id-clicavel') ? e.target : e.target.closest('.id-clicavel');
                const pk = link.getAttribute('data-pk');
                if (pk) {
                    abrirDetalhesSolicitacao(pk);
                }
            } else if (e.target && (e.target.classList.contains('solicitante-clicavel') || e.target.closest('.solicitante-clicavel'))) {
                e.preventDefault();
                const link = e.target.classList.contains('solicitante-clicavel') ? e.target : e.target.closest('.solicitante-clicavel');
                const pk = link.getAttribute('data-pk');
                if (pk) {
                    mostrarDadosSolicitante(pk);
                }
            }
        });
    }
}

// Fechar modal com tecla ESC
document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape') {
        const solicitacoesModal = document.getElementById('solicitacoesModal');
        if (solicitacoesModal && solicitacoesModal.classList.contains('active')) {
            closeSolicitacoesModal();
        }
        const detalhesModal = document.getElementById('modal-ver-solicitacao');
        if (detalhesModal && detalhesModal.style.display === 'flex') {
            closeDetalhesSolicitacao();
        }
        const dadosSolicitanteModal = document.getElementById('modal-dados-solicitante');
        if (dadosSolicitanteModal && dadosSolicitanteModal.style.display === 'flex') {
            closeDadosSolicitante();
        }
    }
});
