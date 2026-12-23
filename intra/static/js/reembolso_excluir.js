(function() {
    var form = document.getElementById('form-excluir-admin');
    if (!form) return;
    form.addEventListener('submit', function(e) {
        if (!confirm('Tem certeza que deseja EXCLUIR permanentemente a solicitação #' + TELA.solicitacao.pk + '? Esta ação não pode ser desfeita.')) {
            e.preventDefault();
        }
    });
})();
