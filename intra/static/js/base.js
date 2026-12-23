// Função para mostrar loading
function showLoading(message = 'Carregando...') {
    const overlay = document.getElementById('loading-overlay');
    const text = document.getElementById('loading-text');
    if (overlay && text) {
        text.textContent = message;
        overlay.classList.add('active');
    }
}

// Função para ocultar loading
function hideLoading() {
    const overlay = document.getElementById('loading-overlay');
    if (overlay) {
        overlay.classList.remove('active');
    }
}

// Função para mostrar popup de sucesso (durationMs opcional; padrão 5s)
function showSuccess(message = 'Operação realizada com sucesso.', durationMs) {
    const overlay = document.getElementById('success-overlay');
    const messageEl = document.getElementById('success-message');
    if (overlay && messageEl) {
        messageEl.textContent = message;
        overlay.style.display = 'flex';
        overlay.classList.add('active');
        if (overlay._successCloseTimer) {
            clearTimeout(overlay._successCloseTimer);
            overlay._successCloseTimer = null;
        }
        var ms = (typeof durationMs === 'number' && durationMs > 0) ? durationMs : 5000;
        overlay._successCloseTimer = setTimeout(function() {
            overlay._successCloseTimer = null;
            hideSuccess();
        }, ms);
    }
}

// Função para ocultar popup de sucesso (global)
function hideSuccess() {
    const overlay = document.getElementById('success-overlay');
    if (overlay) {
        overlay.classList.remove('active');
        // Ocultar completamente após animação
        setTimeout(function() {
            overlay.style.display = 'none';
        }, 350);
    }
}

// Função para mostrar popup de erro
function showError(message = 'Ocorreu um erro ao processar sua solicitação.') {
    const overlay = document.getElementById('error-overlay');
    const messageEl = document.getElementById('error-message');
    if (overlay && messageEl) {
        messageEl.textContent = message;
        overlay.style.display = 'flex';
        overlay.classList.add('active');
        // Fechar automaticamente após 5 segundos
        setTimeout(function() {
            hideError();
        }, 5000);
    }
}

// Função para ocultar popup de erro
function hideError() {
    const overlay = document.getElementById('error-overlay');
    if (overlay) {
        overlay.classList.remove('active');
        // Ocultar completamente após animação
        setTimeout(function() {
            overlay.style.display = 'none';
        }, 350);
    }
}

// Função para mostrar popup de informação
function showInfo(message = 'Informação importante.') {
    const overlay = document.getElementById('info-overlay');
    const messageEl = document.getElementById('info-message');
    if (overlay && messageEl) {
        messageEl.textContent = message;
        overlay.style.display = 'flex';
        overlay.classList.add('active');
        // Fechar automaticamente após 5 segundos
        setTimeout(function() {
            hideInfo();
        }, 5000);
    }
}

// Função para ocultar popup de informação
function hideInfo() {
    const overlay = document.getElementById('info-overlay');
    if (overlay) {
        overlay.classList.remove('active');
        // Ocultar completamente após animação
        setTimeout(function() {
            overlay.style.display = 'none';
        }, 350);
    }
}

// Tornar funções acessíveis globalmente
window.hideSuccess = hideSuccess;
window.hideError = hideError;
window.hideInfo = hideInfo;

// Controlar dropdown do indicador de usuário
document.addEventListener('DOMContentLoaded', function() {
    const userIndicator = document.getElementById('user-indicator');
    const userDropdown = document.getElementById('user-indicator-dropdown');

    if (userIndicator && userDropdown) {
        // Abrir/fechar dropdown ao clicar no indicador
        userIndicator.addEventListener('click', function(e) {
            e.stopPropagation();
            const isActive = userDropdown.classList.contains('active');
            if (isActive) {
                userDropdown.classList.remove('active');
                userIndicator.classList.remove('active');
            } else {
                userDropdown.classList.add('active');
                userIndicator.classList.add('active');
            }
        });

        // Fechar dropdown ao clicar fora
        document.addEventListener('click', function(e) {
            if (!userIndicator.contains(e.target)) {
                userDropdown.classList.remove('active');
                userIndicator.classList.remove('active');
            }
        });

        // Fechar dropdown ao clicar em um item
        const dropdownItems = userDropdown.querySelectorAll('.user-indicator-dropdown-item');
        dropdownItems.forEach(function(item) {
            item.addEventListener('click', function() {
                userDropdown.classList.remove('active');
                userIndicator.classList.remove('active');
            });
        });
    }
});

// Interceptar todos os formulários
document.addEventListener('DOMContentLoaded', function() {
    // Formulários de submissão
    const forms = document.querySelectorAll('form');
    forms.forEach(form => {
        // Verificar se já tem onsubmit definido (inline ou via atributo)
        const existingOnsubmit = form.getAttribute('onsubmit');
        if (existingOnsubmit && existingOnsubmit.includes('showLoading')) {
            // Já tem loading definido, não adicionar outro
            return;
        }

        form.addEventListener('submit', function(e) {
            // Se outro handler preveniu o submit, não mostrar loading
            if (e.defaultPrevented) {
                return;
            }
            const submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');
            if (submitBtn && !form.dataset.noLoading) {
                let message = 'Processando...';

                // Detectar tipo de formulário por classe ou ID
                if (form.id === 'form-reembolso') {
                    var acaoEl = form.querySelector('#acao-reembolso');
                    var acaoVal = acaoEl ? acaoEl.value : '';
                    if (acaoVal === 'rascunho' || window.reembolsoSalvandoRascunho) {
                        message = 'Salvando rascunho...';
                    } else {
                        message = 'Enviando solicitação de reembolso...';
                    }
                } else if (form.id === 'form-rejeitar') {
                    message = 'Rejeitando solicitação...';
                } else if (form.classList.contains('search-form')) {
                    message = 'Buscando solicitações...';
                } else if (form.classList.contains('filters-form')) {
                    message = 'Aplicando filtros...';
                } else if (form.action && form.action.includes('reembolso') && form.action.includes('decidir')) {
                    const acao = form.querySelector('input[name="acao"]');
                    if (acao && acao.value === 'aprovar') {
                        message = 'Aprovando solicitação...';
                    } else if (acao && acao.value === 'rejeitar') {
                        message = 'Rejeitando solicitação...';
                    }
                } else if (form.action && form.action.includes('perfil')) {
                    message = 'Salvando perfil...';
                } else if (form.action && form.action.includes('login')) {
                    message = 'Entrando...';
                } else if (form.action && form.action.includes('completar-cadastro')) {
                    message = 'Completando cadastro...';
                }
                showLoading(message);
            }
        });
    });

    // Links de navegação (exceto logout, links externos e links com onclick)
    const navLinks = document.querySelectorAll('a[href]:not([href^="#"]):not([href^="http"]):not([href*="logout"])');
    navLinks.forEach(link => {
        // Não interceptar se já tem onclick com loading
        const existingOnclick = link.getAttribute('onclick');
        if (existingOnclick && existingOnclick.includes('showLoading')) {
            return;
        }

        link.addEventListener('click', function(e) {
            if (!this.dataset.noLoading && !this.target && !this.classList.contains('pagination-btn')) {
                showLoading('Carregando página...');
            }
        });
    });
});

// Ocultar loading quando a página carregar completamente
window.addEventListener('load', function() {
    hideLoading();
});

// Verificar mensagens do Django e exibir pop-ups apropriados
(function() {
    var successMessages = [];
    var errorMessages = [];
    var infoMessages = [];

    const listas = { success: successMessages, error: errorMessages, info: infoMessages };
    document.querySelectorAll('#mensagens li').forEach(function(item) {
        if (listas[item.dataset.tipo]) listas[item.dataset.tipo].push(item.textContent);
    });

    // Exibir pop-ups quando a página carregar
    window.addEventListener('load', function() {
        setTimeout(function() {
            // Prioridade: erro > sucesso > informação
            if (errorMessages.length > 0) {
                showError(errorMessages[0]);
            } else if (successMessages.length > 0) {
                var msg0 = successMessages[0];
                // Pagamento imediato: +5s no temporizador (10s total)
                var pagouAgora = msg0.indexOf('não foi preciso agendar') !== -1
                    && msg0.indexOf('marcada como paga') !== -1;
                showSuccess(msg0, pagouAgora ? 10000 : undefined);
            } else if (infoMessages.length > 0) {
                showInfo(infoMessages[0]);
            }
        }, 300);
    });
})();

// Ocultar loading em caso de erro
window.addEventListener('error', function() {
    hideLoading();
});

// Fechar popups ao clicar nos botões OK
document.addEventListener('DOMContentLoaded', function() {
    // Popup de sucesso
    const successCloseBtn = document.getElementById('success-close-btn');
    if (successCloseBtn) {
        successCloseBtn.addEventListener('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            hideSuccess();
        });
    }

    const successOverlay = document.getElementById('success-overlay');
    if (successOverlay) {
        successOverlay.addEventListener('click', function(e) {
            if (e.target === this) {
                hideSuccess();
            }
        });
    }

    // Popup de erro
    const errorCloseBtn = document.getElementById('error-close-btn');
    if (errorCloseBtn) {
        errorCloseBtn.addEventListener('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            hideError();
        });
    }

    const errorOverlay = document.getElementById('error-overlay');
    if (errorOverlay) {
        errorOverlay.addEventListener('click', function(e) {
            if (e.target === this) {
                hideError();
            }
        });
    }

    // Popup de informação
    const infoCloseBtn = document.getElementById('info-close-btn');
    if (infoCloseBtn) {
        infoCloseBtn.addEventListener('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            hideInfo();
        });
    }

    const infoOverlay = document.getElementById('info-overlay');
    if (infoOverlay) {
        infoOverlay.addEventListener('click', function(e) {
            if (e.target === this) {
                hideInfo();
            }
        });
    }
});

// Mobile Menu Toggle
(function() {
    const mobileMenuToggle = document.getElementById('mobile-menu-toggle');
    const sidebar = document.getElementById('sidebar');
    const mobileMenuOverlay = document.getElementById('mobile-menu-overlay');

    if (mobileMenuToggle && sidebar && mobileMenuOverlay) {
        function toggleSidebar() {
            sidebar.classList.toggle('active');
            mobileMenuOverlay.classList.toggle('active');
        }

        function closeSidebar() {
            sidebar.classList.remove('active');
            mobileMenuOverlay.classList.remove('active');
        }

        mobileMenuToggle.addEventListener('click', function(e) {
            e.stopPropagation();
            toggleSidebar();
        });

        mobileMenuOverlay.addEventListener('click', closeSidebar);

        // Fechar ao clicar em um link do menu
        const sidebarLinks = sidebar.querySelectorAll('a');
        sidebarLinks.forEach(function(link) {
            link.addEventListener('click', function() {
                if (window.innerWidth <= 768) {
                    closeSidebar();
                }
            });
        });

        // Fechar ao redimensionar para desktop
        let resizeTimer;
        window.addEventListener('resize', function() {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(function() {
                if (window.innerWidth > 768) {
                    closeSidebar();
                }
            }, 250);
        });
    }
})();
