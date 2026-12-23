function iniciarTour() {
    // Verificar se o tour já foi completado (usando localStorage)
    const tourKey = TELA.chaveDoTour;

    // Mostrar caixa de boas-vindas
    const welcomeBox = document.getElementById('tour-welcome-box');
    if (!welcomeBox) {
        console.error('Caixa de boas-vindas não encontrada');
        return;
    }

    // Garantir que está visível e centralizada
    welcomeBox.style.display = 'block';
    welcomeBox.style.pointerEvents = 'auto';
    welcomeBox.style.position = 'fixed';
    welcomeBox.style.top = '50%';
    welcomeBox.style.left = '50%';
    welcomeBox.style.transform = 'translate(-50%, -50%)';
    welcomeBox.style.zIndex = '1000000';

    // Criar overlay escuro
    let overlay = document.getElementById('tour-overlay');
    if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'tour-overlay';
        overlay.style.cssText = 'position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0, 0, 0, 0.7); z-index: 999998; pointer-events: auto;';
        document.body.appendChild(overlay);
    } else {
        overlay.style.display = 'block';
    }

    // Coletar todos os elementos com data-tour-step
    const steps = [];
    const elementos = document.querySelectorAll('[data-tour-step]');

    // Ordenar elementos por data-tour-step
    const elementosOrdenados = Array.from(elementos).sort((a, b) => {
        return parseInt(a.getAttribute('data-tour-step')) - parseInt(b.getAttribute('data-tour-step'));
    });

    // Criar steps para o intro.js (começando do segundo step, pois o primeiro é a caixa de boas-vindas)
    elementosOrdenados.forEach((elemento, index) => {
        // Verificar se é o info-banner (dicas importantes) - sempre colocar acima
        const isInfoBanner = elemento.id === 'info-banner' || elemento.classList.contains('info-banner');

        const step = {
            element: elemento,
            intro: elemento.getAttribute('data-tour-text'),
            title: elemento.getAttribute('data-tour-title'),
            position: isInfoBanner ? 'top' : 'top', // Sempre acima
            scrollTo: isInfoBanner ? 'off' : 'element' // Desabilitar scroll automático para info-banner
        };
        steps.push(step);
    });

    // Variável para controlar se já passou do primeiro step
    let primeiroStepCompleto = false;

    // Função para avançar do primeiro step (caixa de boas-vindas) para o segundo
    function avancarDoPrimeiroStep(e) {
        if (e) {
            e.preventDefault();
            e.stopPropagation();
        }

        if (!primeiroStepCompleto) {
            primeiroStepCompleto = true;
            welcomeBox.style.display = 'none';
            if (overlay && overlay.parentNode) {
                overlay.remove();
            }

            // Configurações do intro.js
            const intro = introJs();

            intro.setOptions({
                steps: steps,
                showProgress: true,
                showBullets: true,
                exitOnOverlayClick: false,
                exitOnEsc: true,
                nextLabel: 'Próximo →',
                prevLabel: '← Anterior',
                skipLabel: '', // Remover botão de pular
                doneLabel: 'Finalizar',
                tooltipClass: 'customTooltip',
                highlightClass: 'customHighlight',
                buttonClass: 'introjs-button',
                showStepNumbers: false
            });

            // Quando o tour for completado
            intro.oncomplete(function() {
                localStorage.setItem(tourKey, 'true');
            });

            // Quando o tour for cancelado (ESC)
            intro.onexit(function() {
                welcomeBox.style.display = 'none';
                if (overlay && overlay.parentNode) {
                    overlay.remove();
                }
            });

            // Função para reposicionar tooltip do info-banner centralizado, mas um pouco para baixo e à esquerda
            function reposicionarTooltipInfoBanner() {
                const tooltip = document.querySelector('.introjs-tooltip');
                if (tooltip) {
                    // Remover todas as classes de posicionamento
                    tooltip.classList.remove('introjs-tooltip-bottom', 'introjs-tooltip-left', 'introjs-tooltip-right', 'introjs-tooltip-top');

                    // Posição centralizada (60% vertical) com pequenos deslocamentos para baixo (20px) e à esquerda (70px)
                    tooltip.style.position = 'fixed';
                    tooltip.style.top = '60%';
                    tooltip.style.left = '50%';
                    tooltip.style.right = 'auto';
                    tooltip.style.bottom = 'auto';
                    tooltip.style.transform = 'translate(calc(-50% - 70px), calc(-50% + 20px))'; // 70px à esquerda, 20px para baixo
                    tooltip.style.margin = '0';
                    tooltip.style.marginTop = '0';
                    tooltip.style.marginBottom = '0';
                    tooltip.style.marginLeft = '0';
                    tooltip.style.marginRight = '0';
                    tooltip.style.maxWidth = '90%';
                    tooltip.style.maxHeight = '80vh';
                    tooltip.style.overflowY = 'auto';
                    tooltip.style.zIndex = '1000002';
                    tooltip.style.pointerEvents = 'auto';

                    // Remover qualquer offset que possa estar sendo aplicado
                    const tooltipParent = tooltip.parentElement;
                    if (tooltipParent) {
                        tooltipParent.style.position = 'fixed';
                        tooltipParent.style.top = '60%';
                        tooltipParent.style.left = '50%';
                        tooltipParent.style.transform = 'translate(calc(-50% - 70px), calc(-50% + 20px))';
                    }

                    // Remover seta do tooltip
                    const arrow = tooltip.querySelector('.introjs-arrow');
                    if (arrow) {
                        arrow.style.display = 'none';
                    }

                    // Garantir que os botões sejam clicáveis
                    const buttons = tooltip.querySelectorAll('button, a');
                    buttons.forEach(function(btn) {
                        btn.style.pointerEvents = 'auto';
                        btn.style.zIndex = '1000003';
                    });
                }
            }

            // Quando mudar de step - ajustar scroll para info-banner
            intro.onchange(function(targetElement) {
                if (targetElement) {
                    const isInfoBanner = targetElement.id === 'info-banner' || targetElement.classList.contains('info-banner');
                    if (isInfoBanner) {
                        // Reposicionar tooltip centralizado, mas um pouco para baixo e à esquerda
                        reposicionarTooltipInfoBanner();
                        setTimeout(reposicionarTooltipInfoBanner, 50);
                        setTimeout(reposicionarTooltipInfoBanner, 100);
                        setTimeout(reposicionarTooltipInfoBanner, 200);
                        setTimeout(reposicionarTooltipInfoBanner, 300);
                        setTimeout(reposicionarTooltipInfoBanner, 500);

                        // Usar setInterval para continuar reposicionando enquanto estiver no info-banner
                        const reposicionarInterval = setInterval(function() {
                            const currentElement = document.querySelector('.introjs-showElement, .introjs-relativePosition');
                            if (currentElement && (currentElement.id === 'info-banner' || currentElement.classList.contains('info-banner'))) {
                                reposicionarTooltipInfoBanner();
                            } else {
                                clearInterval(reposicionarInterval);
                            }
                        }, 100);

                        // Limpar intervalo após 10 segundos
                        setTimeout(function() {
                            clearInterval(reposicionarInterval);
                        }, 10000);
                    } else {
                        // Para outros elementos, resetar estilos do tooltip
                        const tooltip = document.querySelector('.introjs-tooltip');
                        if (tooltip) {
                            tooltip.style.position = '';
                            tooltip.style.top = '';
                            tooltip.style.left = '';
                            tooltip.style.right = '';
                            tooltip.style.bottom = '';
                            tooltip.style.transform = '';
                            tooltip.style.maxWidth = '';
                            tooltip.style.zIndex = '';
                            tooltip.style.marginTop = '';
                            tooltip.style.marginBottom = '';

                            // Restaurar seta
                            const arrow = tooltip.querySelector('.introjs-arrow');
                            if (arrow) {
                                arrow.style.display = '';
                            }
                        }
                    }
                }
            });

            // Iniciar o tour a partir do segundo step
            intro.start();
        }
    }

    // Remover botão anterior se existir
    const botaoAnterior = welcomeBox.querySelector('button');
    if (botaoAnterior) {
        botaoAnterior.remove();
    }

    // Adicionar botão "Próximo" na caixa de boas-vindas
    const botaoProximo = document.createElement('button');
    botaoProximo.textContent = 'Próximo →';
    botaoProximo.style.cssText = 'background: #34495e; color: white; border: none; padding: 0.75rem 2rem; border-radius: 6px; font-weight: 600; font-size: 1rem; cursor: pointer; transition: all 0.2s; margin-top: 1rem; pointer-events: auto;';
    botaoProximo.onmouseover = function() {
        this.style.transform = 'translateY(-2px)';
        this.style.boxShadow = '0 4px 12px rgba(0,0,0,0.3)';
    };
    botaoProximo.onmouseout = function() {
        this.style.transform = 'translateY(0)';
        this.style.boxShadow = 'none';
    };
    botaoProximo.onclick = avancarDoPrimeiroStep;
    botaoProximo.addEventListener('click', avancarDoPrimeiroStep, true);
    const linksManuais = welcomeBox.querySelector('.tour-manual-links');
    if (linksManuais) {
        welcomeBox.insertBefore(botaoProximo, linksManuais);
    } else {
        welcomeBox.appendChild(botaoProximo);
    }

    // Permitir fechar com ESC também no primeiro step
    function fecharComEsc(e) {
        if (e.key === 'Escape' && !primeiroStepCompleto) {
            welcomeBox.style.display = 'none';
            if (overlay && overlay.parentNode) {
                overlay.remove();
            }
            document.removeEventListener('keydown', fecharComEsc);
        }
    }
    document.addEventListener('keydown', fecharComEsc);
}

// Não mostrar tour automaticamente - apenas quando o usuário clicar no botão
