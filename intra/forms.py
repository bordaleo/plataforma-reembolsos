import re
import unicodedata

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail.message import EmailMessage, sanitize_address
from django.core.validators import validate_email
from django.db.models import Q
from .tentativas import erro_na_senha
from . import documentos, empresa, site
from .models import Configuracao, PerfilSolicitante
from .gestores import erro_na_troca
from .textos import chave_de_pagamento, nome_visivel

User = get_user_model()


def _validar_documento_por_tipo(valor, tipo_pessoa):
    """A empresa informa CNPJ. Para pagar, serve CPF ou CNPJ."""
    if tipo_pessoa == "PJ":
        if not documentos.cnpj_valido(valor):
            raise forms.ValidationError("CNPJ inválido. Confira os números.")
    elif not documentos.valido(valor):
        raise forms.ValidationError(documentos.ERRO)
    return valor


def _validar_se_mudou(valor, tipo_pessoa, gravado):
    """O documento antigo e inválido que já estava no cadastro não impede de corrigir o resto."""
    antes = documentos.comparavel(gravado)
    if documentos.comparavel(valor) != antes or not antes and valor.strip() != (gravado or "").strip():
        _validar_documento_por_tipo(valor, tipo_pessoa)


def _validar_nome(form, falta):
    """O nome sai em e-mails e no documento: uma linha só e com alguma letra ou número."""
    nome = nome_visivel(form.cleaned_data.get("nome_solicitante"))
    if not nome:
        raise forms.ValidationError(
            "Informe a razão social." if form.data.get("tipo_pessoa", "").strip() == "PJ" else falta
        )
    return nome


def _validar_carteira_digital(chave):
    """A chave vai para `conta_numero`, que é cifrado: o banco não confere o texto."""
    maximo = PerfilSolicitante._meta.get_field("conta_numero").max_length
    if len(chave) > maximo:
        raise forms.ValidationError(f"Chave da carteira digital: use até {maximo} caracteres.")


class EmailQueRecebe(forms.EmailField):
    """O que não aparece na tela sai, porque vem junto quando se copia um e-mail e impede a resposta."""

    def to_python(self, valor):
        return "".join(c for c in super().to_python(valor) if unicodedata.category(c) != "Cf").strip()

    def clean(self, valor):
        email = super().clean(valor)
        try:
            # Como o envio faz, cabeçalho e destinatário: o que falha aqui nunca sairia. Os erros são de vários tipos.
            EmailMessage(from_email="a@example.com", to=[email]).message().as_bytes()
            sanitize_address(email, "utf-8")
        except Exception:
            raise forms.ValidationError(self.error_messages.get("invalid", validate_email.message), code="invalid")
        return email


class LoginForm(forms.Form):
    email = forms.EmailField(
        label="E-mail",
        widget=forms.EmailInput(attrs={"placeholder": "seu@email.com", "autofocus": True}),
    )
    password = forms.CharField(
        label="Senha",
        strip=False,  # veja `tentativas.senha_confere`
        widget=forms.PasswordInput(attrs={"placeholder": "••••••••"}),
    )


class EsqueceuAcessoForm(forms.Form):
    email = EmailQueRecebe(
        label="E-mail",
        max_length=254,  # o tamanho da coluna
        error_messages={"max_length": "O e-mail é longo demais."},
        widget=forms.EmailInput(attrs={"placeholder": "seu@email.com", "autofocus": True}),
    )


class CompletarCadastroForm(forms.ModelForm):
    BANCOS_CHOICES = [
        ('', 'Selecione...'),
        ('Banco do Brasil', 'Banco do Brasil'),
        ('Bradesco', 'Bradesco'),
        ('Itaú', 'Itaú'),
        ('Santander', 'Santander'),
        ('Caixa Econômica Federal', 'Caixa Econômica Federal'),
        ('Banco Inter', 'Banco Inter'),
        ('Nubank', 'Nubank'),
        ('Banco Original', 'Banco Original'),
        ('Banrisul', 'Banrisul'),
        ('Banco Safra', 'Banco Safra'),
        ('BTG Pactual', 'BTG Pactual'),
        ('Banco Pan', 'Banco Pan'),
        ('Banco Votorantim', 'Banco Votorantim'),
        ('Banco C6', 'Banco C6'),
        ('Banco Next', 'Banco Next'),
        ('Banco Neon', 'Banco Neon'),
        ('Banco Digio', 'Banco Digio'),
        ('Banco Will', 'Banco Will'),
        ('Banco Sofisa', 'Banco Sofisa'),
        ('Banco Rendimento', 'Banco Rendimento'),
        ('Carteira Digital', 'Carteira Digital'),
        ('Outro', 'Outro'),
    ]

    banco_pix_select = forms.ChoiceField(
        label="Banco",
        choices=BANCOS_CHOICES,
        required=False,
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    banco_transf_select = forms.ChoiceField(
        label="Banco",
        choices=BANCOS_CHOICES,
        required=False,
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        # Definir valores iniciais dos campos de seleção de banco
        if self.instance:
            if self.instance.banco_pix:
                banco_pix_value = self.instance.banco_pix
                if banco_pix_value and banco_pix_value in [choice[0] for choice in self.BANCOS_CHOICES]:
                    self.initial['banco_pix_select'] = banco_pix_value
                elif banco_pix_value:
                    self.initial['banco_pix_select'] = 'Outro'
            if self.instance.banco:
                banco_value = self.instance.banco
                if banco_value and banco_value in [choice[0] for choice in self.BANCOS_CHOICES]:
                    self.initial['banco_transf_select'] = banco_value
                elif banco_value:
                    self.initial['banco_transf_select'] = 'Outro'

    class Meta:
        model = PerfilSolicitante
        fields = [
            "nome_solicitante",
            "tipo_pessoa",
            "cnpj",
            "forma_pagamento",
            "chave_pix",
            "banco_pix",
            "cpf_pix",
            "banco",
            "agencia",
            "conta_tipo",
            "conta_numero",
            "cpf_transferencia",
        ]
        widgets = {
            "nome_solicitante": forms.HiddenInput(),
            "tipo_pessoa": forms.Select(attrs={"class": "form-control"}),
            "cnpj": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "00.000.000/0000-00",
            }),
            "forma_pagamento": forms.Select(attrs={"class": "form-control"}),
            "chave_pix": forms.TextInput(attrs={"placeholder": "CPF, e-mail, telefone ou chave aleatória"}),
            "banco_pix": forms.HiddenInput(),
            "cpf_pix": forms.TextInput(attrs={"placeholder": "CPF ou CNPJ"}),
            "banco": forms.HiddenInput(),
            "agencia": forms.TextInput(attrs={"placeholder": "0000", "maxlength": "4"}),
            "conta_numero": forms.TextInput(attrs={"placeholder": "000000", "maxlength": "8"}),
            "cpf_transferencia": forms.TextInput(attrs={"placeholder": "CPF ou CNPJ"}),
        }
        labels = {
            "nome_solicitante": "Nome / Razão social",
            "tipo_pessoa": "Tipo de pessoa",
            "cnpj": "CNPJ",
            "forma_pagamento": "Forma de pagamento",
            "chave_pix": "Chave PIX",
            "banco_pix": "Banco",
            "cpf_pix": "CPF/CNPJ",
            "banco": "Banco",
            "agencia": "Agência",
            "conta_tipo": "Tipo de conta",
            "conta_numero": "Conta Corrente ou Poupança",
            "cpf_transferencia": "CPF/CNPJ",
        }

    def clean_nome_solicitante(self):
        return _validar_nome(self, "Este campo é obrigatório.")

    def clean_tipo_pessoa(self):
        tipo = self.cleaned_data.get("tipo_pessoa", "").strip()
        if not tipo:
            raise forms.ValidationError("Este campo é obrigatório.")
        return tipo

    def clean_cnpj(self):
        cnpj = self.cleaned_data.get("cnpj", "").strip()
        tipo_pessoa = self.data.get("tipo_pessoa", "").strip()
        if tipo_pessoa == "PJ":
            if not cnpj:
                raise forms.ValidationError("Informe o CNPJ da empresa.")
            _validar_documento_por_tipo(cnpj, "PJ")
        elif tipo_pessoa == "PF":
            cnpj = ""
        return cnpj

    def clean_forma_pagamento(self):
        forma = self.cleaned_data.get("forma_pagamento", "").strip()
        if not forma:
            raise forms.ValidationError("Este campo é obrigatório.")
        return forma

    def clean_chave_pix(self):
        chave_pix = chave_de_pagamento(self.cleaned_data.get("chave_pix"))
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not chave_pix:
            raise forms.ValidationError("Este campo é obrigatório.")
        return chave_pix

    def clean_banco_pix(self):
        banco_pix = self.cleaned_data.get("banco_pix", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not banco_pix:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_pix

    def clean_cpf_pix(self):
        cpf_pix = self.cleaned_data.get("cpf_pix", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX":
            if not cpf_pix:
                raise forms.ValidationError("Este campo é obrigatório.")
            # Pagamento aceita CPF ou CNPJ, independente do tipo de pessoa
            _validar_documento_por_tipo(cpf_pix, "")
        return cpf_pix

    def clean_banco(self):
        banco = self.cleaned_data.get("banco", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not banco:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco

    def clean_agencia(self):
        agencia = self.cleaned_data.get("agencia", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not agencia:
            raise forms.ValidationError("Este campo é obrigatório.")
        return agencia

    def clean_conta_tipo(self):
        conta_tipo = self.cleaned_data.get("conta_tipo", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not conta_tipo:
            raise forms.ValidationError("Este campo é obrigatório.")
        return conta_tipo

    def clean_conta_numero(self):
        conta_numero = self.cleaned_data.get("conta_numero", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not conta_numero:
            raise forms.ValidationError("Este campo é obrigatório.")
        return conta_numero

    def clean_cpf_transferencia(self):
        cpf_transferencia = self.cleaned_data.get("cpf_transferencia", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA":
            if not cpf_transferencia:
                raise forms.ValidationError("Este campo é obrigatório.")
            # Pagamento aceita CPF ou CNPJ, independente do tipo de pessoa
            _validar_documento_por_tipo(cpf_transferencia, "")
        return cpf_transferencia

    def clean_banco_pix_select(self):
        banco_pix_select = self.cleaned_data.get("banco_pix_select", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not banco_pix_select:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_pix_select

    def clean_banco_transf_select(self):
        banco_transf_select = self.cleaned_data.get("banco_transf_select", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not banco_transf_select:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_transf_select

    def clean(self):
        cleaned_data = super().clean()
        forma_pagamento = cleaned_data.get("forma_pagamento", "")
        
        # Transferir valores dos campos de seleção para os campos hidden
        if forma_pagamento == "PIX":
            banco_pix_select = cleaned_data.get("banco_pix_select", "").strip()
            if banco_pix_select == "Outro":
                banco_pix_value = self.data.get("banco_pix", "").strip()
                if banco_pix_value:
                    cleaned_data["banco_pix"] = banco_pix_value
                else:
                    cleaned_data["banco_pix"] = banco_pix_select
            else:
                cleaned_data["banco_pix"] = banco_pix_select
            cleaned_data["banco"] = ""
            cleaned_data["agencia"] = ""
            cleaned_data["conta_tipo"] = ""
            cleaned_data["conta_numero"] = ""
            cleaned_data["cpf_transferencia"] = ""
        elif forma_pagamento == "TRANSFERENCIA":
            banco_transf_select = cleaned_data.get("banco_transf_select", "").strip()
            if banco_transf_select == "Outro":
                banco_value = self.data.get("banco", "").strip()
                if banco_value:
                    cleaned_data["banco"] = banco_value
                else:
                    cleaned_data["banco"] = banco_transf_select
            else:
                cleaned_data["banco"] = banco_transf_select
            cleaned_data["banco_pix"] = ""
            cleaned_data["chave_pix"] = ""
            cleaned_data["cpf_pix"] = ""
            if cleaned_data["banco"] == "Carteira Digital":
                _validar_carteira_digital(chave_de_pagamento(self.data.get("carteira_digital")))
        
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        tipo_pessoa = self.cleaned_data.get("tipo_pessoa", "")

        if tipo_pessoa:
            instance.tipo_pessoa = tipo_pessoa

        if tipo_pessoa == "PJ":
            instance.cnpj = self.cleaned_data.get("cnpj", "").strip()
        else:
            instance.cnpj = ""

        if forma_pagamento:
            instance.forma_pagamento = forma_pagamento

        if forma_pagamento == "PIX":
            instance.banco_pix = self.cleaned_data.get("banco_pix", "").strip()
            instance.chave_pix = self.cleaned_data.get("chave_pix", "").strip()
            instance.cpf_pix = self.cleaned_data.get("cpf_pix", "").strip()
            instance.banco = ""
            instance.agencia = ""
            instance.conta_tipo = ""
            instance.conta_numero = ""
            instance.cpf_transferencia = ""
        elif forma_pagamento == "TRANSFERENCIA":
            instance.banco = self.cleaned_data.get("banco", "").strip()
            banco_selecionado = instance.banco

            if banco_selecionado == "Carteira Digital":
                carteira_digital = chave_de_pagamento(self.data.get("carteira_digital"))
                if carteira_digital:
                    instance.conta_numero = carteira_digital
                instance.agencia = ""
                instance.conta_tipo = ""
            else:
                instance.agencia = self.cleaned_data.get("agencia", "").strip()
                instance.conta_tipo = self.cleaned_data.get("conta_tipo", "").strip()
                instance.conta_numero = self.cleaned_data.get("conta_numero", "").strip()

            instance.cpf_transferencia = self.cleaned_data.get("cpf_transferencia", "").strip()
            instance.banco_pix = ""
            instance.chave_pix = ""
            instance.cpf_pix = ""

        if commit:
            instance.save(update_fields=self.Meta.fields)  # o convite pode estar saindo neste instante
        return instance


class EditarPagamentoForm(forms.ModelForm):
    """Formulário para editar apenas dados de pagamento no perfil."""
    
    BANCOS_CHOICES = [
        ('', 'Selecione...'),
        ('Banco do Brasil', 'Banco do Brasil'),
        ('Bradesco', 'Bradesco'),
        ('Itaú', 'Itaú'),
        ('Santander', 'Santander'),
        ('Caixa Econômica Federal', 'Caixa Econômica Federal'),
        ('Banco Inter', 'Banco Inter'),
        ('Nubank', 'Nubank'),
        ('Banco Original', 'Banco Original'),
        ('Banrisul', 'Banrisul'),
        ('Banco Safra', 'Banco Safra'),
        ('BTG Pactual', 'BTG Pactual'),
        ('Banco Pan', 'Banco Pan'),
        ('Banco Votorantim', 'Banco Votorantim'),
        ('Banco C6', 'Banco C6'),
        ('Banco Next', 'Banco Next'),
        ('Banco Neon', 'Banco Neon'),
        ('Banco Digio', 'Banco Digio'),
        ('Banco Will', 'Banco Will'),
        ('Banco Sofisa', 'Banco Sofisa'),
        ('Banco Rendimento', 'Banco Rendimento'),
        ('Carteira Digital', 'Carteira Digital'),
        ('Outro', 'Outro'),
    ]
    
    banco_pix_select = forms.ChoiceField(
        label="Banco",
        choices=BANCOS_CHOICES,
        required=False,
        widget=forms.Select(attrs={
            "class": "form-control"
        }),
    )
    banco_transf_select = forms.ChoiceField(
        label="Banco",
        choices=BANCOS_CHOICES,
        required=False,
        widget=forms.Select(attrs={
            "class": "form-control"
        }),
    )
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        # Definir valores iniciais dos campos de seleção de banco
        if self.instance:
            if self.instance.banco_pix:
                banco_pix_value = self.instance.banco_pix
                # Verificar se o valor está nas choices
                if banco_pix_value and banco_pix_value in [choice[0] for choice in self.BANCOS_CHOICES]:
                    self.initial['banco_pix_select'] = banco_pix_value
                elif banco_pix_value:
                    # Se não estiver nas choices, usar "Outro"
                    self.initial['banco_pix_select'] = 'Outro'
            if self.instance.banco:
                banco_value = self.instance.banco
                # Verificar se o valor está nas choices
                if banco_value and banco_value in [choice[0] for choice in self.BANCOS_CHOICES]:
                    self.initial['banco_transf_select'] = banco_value
                elif banco_value:
                    # Se não estiver nas choices, usar "Outro"
                    self.initial['banco_transf_select'] = 'Outro'

    class Meta:
        model = PerfilSolicitante
        fields = [
            "forma_pagamento",
            "chave_pix",
            "banco_pix",
            "cpf_pix",
            "banco",
            "agencia",
            "conta_tipo",
            "conta_numero",
            "cpf_transferencia",
        ]
        widgets = {
            "forma_pagamento": forms.Select(attrs={"class": "form-control"}),
            "chave_pix": forms.TextInput(attrs={"placeholder": "CPF, e-mail, telefone ou chave aleatória"}),
            "banco_pix": forms.HiddenInput(),
            "cpf_pix": forms.TextInput(attrs={"placeholder": "CPF ou CNPJ"}),
            "banco": forms.HiddenInput(),
            "agencia": forms.TextInput(attrs={"placeholder": "0000", "maxlength": "4"}),
            "conta_numero": forms.TextInput(attrs={"placeholder": "000000", "maxlength": "8"}),
            "cpf_transferencia": forms.TextInput(attrs={"placeholder": "CPF ou CNPJ"}),
        }
        labels = {
            "forma_pagamento": "Forma de pagamento",
            "chave_pix": "Chave PIX",
            "banco_pix": "Banco",
            "cpf_pix": "CPF/CNPJ",
            "banco": "Banco",
            "agencia": "Agência",
            "conta_tipo": "Tipo de conta",
            "conta_numero": "Conta Corrente ou Poupança",
            "cpf_transferencia": "CPF/CNPJ",
        }

    def clean_forma_pagamento(self):
        forma = self.cleaned_data.get("forma_pagamento", "").strip()
        if not forma:
            raise forms.ValidationError("Este campo é obrigatório.")
        return forma

    def clean_chave_pix(self):
        chave_pix = chave_de_pagamento(self.cleaned_data.get("chave_pix"))
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not chave_pix:
            raise forms.ValidationError("Este campo é obrigatório.")
        return chave_pix

    def clean_banco_pix(self):
        banco_pix = self.cleaned_data.get("banco_pix", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not banco_pix:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_pix

    def clean_cpf_pix(self):
        cpf_pix = self.cleaned_data.get("cpf_pix", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX":
            if not cpf_pix:
                raise forms.ValidationError("Este campo é obrigatório.")
            # Pagamento aceita CPF ou CNPJ, independente do tipo de pessoa
            _validar_se_mudou(cpf_pix, "", self.instance.cpf_pix)
        return cpf_pix

    def clean_banco(self):
        banco = self.cleaned_data.get("banco", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not banco:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco

    def clean_agencia(self):
        agencia = self.cleaned_data.get("agencia", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not agencia:
            raise forms.ValidationError("Este campo é obrigatório.")
        return agencia

    def clean_conta_tipo(self):
        conta_tipo = self.cleaned_data.get("conta_tipo", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not conta_tipo:
            raise forms.ValidationError("Este campo é obrigatório.")
        return conta_tipo

    def clean_conta_numero(self):
        conta_numero = self.cleaned_data.get("conta_numero", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not conta_numero:
            raise forms.ValidationError("Este campo é obrigatório.")
        return conta_numero

    def clean_cpf_transferencia(self):
        cpf_transferencia = self.cleaned_data.get("cpf_transferencia", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA":
            if not cpf_transferencia:
                raise forms.ValidationError("Este campo é obrigatório.")
            # Pagamento aceita CPF ou CNPJ, independente do tipo de pessoa
            _validar_se_mudou(cpf_transferencia, "", self.instance.cpf_transferencia)
        return cpf_transferencia

    def clean_banco_pix_select(self):
        banco_pix_select = self.cleaned_data.get("banco_pix_select", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "PIX" and not banco_pix_select:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_pix_select

    def clean_banco_transf_select(self):
        banco_transf_select = self.cleaned_data.get("banco_transf_select", "").strip()
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")
        if forma_pagamento == "TRANSFERENCIA" and not banco_transf_select:
            raise forms.ValidationError("Este campo é obrigatório.")
        return banco_transf_select

    def clean(self):
        cleaned_data = super().clean()
        forma_pagamento = cleaned_data.get("forma_pagamento", "")

        if forma_pagamento == "PIX":
            banco_pix_select = cleaned_data.get("banco_pix_select", "").strip()
            if banco_pix_select == "Outro":
                banco_pix_value = self.data.get("banco_pix", "").strip()
                if banco_pix_value:
                    cleaned_data["banco_pix"] = banco_pix_value
                else:
                    cleaned_data["banco_pix"] = banco_pix_select
            else:
                cleaned_data["banco_pix"] = banco_pix_select
            cleaned_data["banco"] = ""
            cleaned_data["agencia"] = ""
            cleaned_data["conta_tipo"] = ""
            cleaned_data["conta_numero"] = ""
            cleaned_data["cpf_transferencia"] = ""
        elif forma_pagamento == "TRANSFERENCIA":
            banco_transf_select = cleaned_data.get("banco_transf_select", "").strip()
            if banco_transf_select == "Outro":
                banco_value = self.data.get("banco", "").strip()
                if banco_value:
                    cleaned_data["banco"] = banco_value
                else:
                    cleaned_data["banco"] = banco_transf_select
            else:
                cleaned_data["banco"] = banco_transf_select
            cleaned_data["banco_pix"] = ""
            cleaned_data["chave_pix"] = ""
            cleaned_data["cpf_pix"] = ""
            if cleaned_data["banco"] == "Carteira Digital":
                _validar_carteira_digital(chave_de_pagamento(self.data.get("carteira_digital")))

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        forma_pagamento = self.cleaned_data.get("forma_pagamento", "")

        if forma_pagamento:
            instance.forma_pagamento = forma_pagamento

        if forma_pagamento == "PIX":
            instance.banco_pix = self.cleaned_data.get("banco_pix", "").strip()
            instance.chave_pix = self.cleaned_data.get("chave_pix", "").strip()
            instance.cpf_pix = self.cleaned_data.get("cpf_pix", "").strip()
            instance.banco = ""
            instance.agencia = ""
            instance.conta_tipo = ""
            instance.conta_numero = ""
            instance.cpf_transferencia = ""
        elif forma_pagamento == "TRANSFERENCIA":
            instance.banco = self.cleaned_data.get("banco", "").strip()
            banco_selecionado = instance.banco

            if banco_selecionado == "Carteira Digital":
                carteira_digital = chave_de_pagamento(self.data.get("carteira_digital"))
                if carteira_digital:
                    instance.conta_numero = carteira_digital
                instance.agencia = ""
                instance.conta_tipo = ""
            else:
                instance.agencia = self.cleaned_data.get("agencia", "").strip()
                instance.conta_tipo = self.cleaned_data.get("conta_tipo", "").strip()
                instance.conta_numero = self.cleaned_data.get("conta_numero", "").strip()

            instance.cpf_transferencia = self.cleaned_data.get("cpf_transferencia", "").strip()
            instance.banco_pix = ""
            instance.chave_pix = ""
            instance.cpf_pix = ""

        if commit:
            instance.save(update_fields=self.Meta.fields)  # o convite pode estar saindo neste instante
        return instance


class EditarDadosAcessoForm(forms.ModelForm):
    """Formulário para editar tipo de pessoa, nome/razão social e CNPJ no perfil."""

    class Meta:
        model = PerfilSolicitante
        fields = ["tipo_pessoa", "nome_solicitante", "cnpj"]
        widgets = {
            "tipo_pessoa": forms.Select(attrs={"class": "form-control"}),
            "nome_solicitante": forms.HiddenInput(),
            "cnpj": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "00.000.000/0000-00",
            }),
        }
        labels = {
            "tipo_pessoa": "Tipo de pessoa",
            "nome_solicitante": "Nome / Razão social",
            "cnpj": "CNPJ",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cadastros antigos sem tipo são Pessoa Física
        if self.instance and not (getattr(self.instance, "tipo_pessoa", "") or "").strip():
            self.initial["tipo_pessoa"] = "PF"
            self.fields["tipo_pessoa"].initial = "PF"

    def clean_tipo_pessoa(self):
        tipo = self.cleaned_data.get("tipo_pessoa", "").strip()
        if not tipo:
            raise forms.ValidationError("Este campo é obrigatório.")
        return tipo

    def clean_nome_solicitante(self):
        return _validar_nome(self, "Informe o nome completo.")

    def clean_cnpj(self):
        cnpj = self.cleaned_data.get("cnpj", "").strip()
        tipo_pessoa = self.data.get("tipo_pessoa", "").strip()
        if tipo_pessoa == "PJ":
            if not cnpj:
                raise forms.ValidationError("Informe o CNPJ da empresa.")
            _validar_se_mudou(cnpj, "PJ", self.instance.cnpj)
        else:
            cnpj = ""
        return cnpj

    def save(self, commit=True):
        instance = super().save(commit=False)
        tipo_pessoa = self.cleaned_data.get("tipo_pessoa", "")
        instance.tipo_pessoa = tipo_pessoa
        instance.nome_solicitante = self.cleaned_data.get("nome_solicitante", "").strip()
        if tipo_pessoa == "PJ":
            instance.cnpj = self.cleaned_data.get("cnpj", "").strip()
        else:
            instance.cnpj = ""
        if commit:
            # Só estes campos: o PIX ou a conta podem ter mudado enquanto a tela estava aberta.
            instance.save(update_fields=self.Meta.fields)
        return instance


class AdminAlterarSenhaForm(forms.Form):
    """Gestor administrativo redefine a senha de um usuário (sem senha atual)."""

    nova_senha = forms.CharField(
        label="Nova senha",
        widget=forms.PasswordInput(attrs={
            "placeholder": "Digite a nova senha",
            "class": "form-control",
            "autocomplete": "new-password",
        }),
        required=True,
        min_length=8,
        error_messages={
            "required": "Informe a nova senha.",
            "min_length": "A senha deve ter pelo menos 8 caracteres.",
        },
    )
    confirmar_senha = forms.CharField(
        label="Confirmar nova senha",
        widget=forms.PasswordInput(attrs={
            "placeholder": "Confirme a nova senha",
            "class": "form-control",
            "autocomplete": "new-password",
        }),
        required=True,
        error_messages={"required": "Confirme a nova senha."},
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_nova_senha(self):
        nova_senha = self.cleaned_data.get("nova_senha")
        if nova_senha:
            try:
                validate_password(nova_senha, self.user)
            except ValidationError as e:
                raise forms.ValidationError(list(e.messages))
        return nova_senha

    def clean(self):
        cleaned_data = super().clean()
        nova_senha = cleaned_data.get("nova_senha")
        confirmar_senha = cleaned_data.get("confirmar_senha")
        if nova_senha and confirmar_senha and nova_senha != confirmar_senha:
            self.add_error("confirmar_senha", "As senhas não coincidem.")
        return cleaned_data


class AdminEditarAcessoForm(EditarDadosAcessoForm):
    """Edição de acesso pelo gestor administrativo, incluindo e-mail."""

    email = forms.EmailField(
        label="E-mail",
        widget=forms.EmailInput(attrs={
            "class": "form-control",
            "placeholder": "seu@email.com",
        }),
        required=True,
        max_length=254,
        error_messages={"max_length": "O e-mail é longo demais."},
    )
    senha_atual = forms.CharField(
        label="Sua senha atual, para trocar o e-mail",
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "current-password"}),
    )

    def __init__(self, *args, **kwargs):
        self.pede_senha = kwargs.pop("pede_senha", False)
        self.usuario = kwargs.pop("usuario", None)
        self.muda_email = kwargs.pop("muda_email", True)
        super().__init__(*args, **kwargs)
        if self.usuario:
            self.fields["email"].initial = self.usuario.email
        if not self.pede_senha:
            del self.fields["senha_atual"]
        if not self.muda_email:
            self.fields["email"].disabled = True
            self.fields["email"].required = False

    def clean_email(self):
        if not self.muda_email:
            if self.data.get("email", self.usuario.email).strip().lower() != self.usuario.email.lower():
                raise forms.ValidationError("O e-mail desta conta só muda no painel de administração.")
            return self.usuario.email
        email = self.cleaned_data.get("email", "").strip().lower()
        if not email:
            raise forms.ValidationError("Informe o e-mail.")
        # O nome de usuário acompanha o e-mail e também não se repete.
        qs = User.objects.filter(Q(email__iexact=email) | Q(username=email[:150]))
        if self.usuario:
            qs = qs.exclude(pk=self.usuario.pk)
        if qs.exists():
            raise forms.ValidationError("Já existe um usuário com este e-mail.")
        if self.usuario and (erro := erro_na_troca(self.usuario, email)):
            raise forms.ValidationError(erro)
        return email

    def clean(self):
        dados = super().clean()
        # Quem achar a sessão aberta não pode levar a conta: só a senha muda o e-mail de quem entrou.
        if self.pede_senha and dados.get("email") and dados["email"] != self.usuario.email.lower():
            erro = erro_na_senha(self.usuario, dados.get("senha_atual"))
            if erro:
                self.add_error("senha_atual", erro)
        return dados

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self.usuario and self.muda_email:
            email = self.cleaned_data.get("email", "").strip().lower()
            self.usuario.email = email
            # Mantém username alinhado ao e-mail (padrão do sistema)
            self.usuario.username = email[:150]
            if commit:
                self.usuario.save(update_fields=["email", "username"])
        if commit:
            instance.save(update_fields=self.Meta.fields)
        return instance


class TrocarSenhaForm(forms.Form):
    """Formulário para trocar a senha do usuário."""

    senha_atual = forms.CharField(
        label="Senha atual",
        strip=False,
        widget=forms.PasswordInput(attrs={
            "placeholder": "Digite sua senha atual",
            "class": "form-control"
        }),
        required=True
    )

    nova_senha = forms.CharField(
        label="Nova senha",
        widget=forms.PasswordInput(attrs={
            "placeholder": "Digite sua nova senha",
            "class": "form-control"
        }),
        required=True,
        min_length=8
    )

    confirmar_senha = forms.CharField(
        label="Confirmar nova senha",
        widget=forms.PasswordInput(attrs={
            "placeholder": "Confirme sua nova senha",
            "class": "form-control"
        }),
        required=True
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_senha_atual(self):
        senha_atual = self.cleaned_data.get("senha_atual")
        erro = erro_na_senha(self.user, senha_atual)
        if erro:
            raise forms.ValidationError(erro)
        return senha_atual

    def clean_nova_senha(self):
        nova_senha = self.cleaned_data.get("nova_senha")
        if nova_senha:
            try:
                validate_password(nova_senha, self.user)
            except ValidationError as e:
                raise forms.ValidationError(e.messages)
        return nova_senha

    def clean(self):
        cleaned_data = super().clean()
        nova_senha = cleaned_data.get("nova_senha")
        confirmar_senha = cleaned_data.get("confirmar_senha")
        senha_atual = cleaned_data.get("senha_atual")

        if nova_senha and confirmar_senha:
            if nova_senha != confirmar_senha:
                raise forms.ValidationError("As senhas não coincidem.")

        if nova_senha and senha_atual:
            if self.user.check_password(nova_senha):
                raise forms.ValidationError("A nova senha deve ser diferente da senha atual.")

        return cleaned_data


class ConfiguracaoForm(forms.ModelForm):
    """Marca e regras da empresa."""

    novo_logo = forms.FileField(
        required=False, widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"})
    )
    tirar_logo = forms.BooleanField(required=False)

    class Meta:
        model = Configuracao
        fields = [
            "nome", "cor", "cidade", "financeiro_aprova_proprio", "pessoas_diferentes",
            "exigir_segundo_fator", "limite_por_pedido", "valor_km", "nota_aceita", "cnpj",
        ]
        widgets = {
            "cor": forms.TextInput(attrs={"type": "color"}),
            "limite_por_pedido": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
            "valor_km": forms.NumberInput(attrs={"min": "0.01", "max": "99.99", "step": "0.01"}),
        }

    cor_mudou = False

    def clean_nome(self):
        return " ".join(self.cleaned_data["nome"].split())

    def clean_cor(self):
        cor = self.cleaned_data["cor"].lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", cor):
            raise forms.ValidationError("Escolha uma cor válida.")
        legivel = empresa.cor_legivel(cor)
        self.cor_mudou = legivel != cor
        return legivel

    def clean_cidade(self):
        cidade = nome_visivel(self.cleaned_data["cidade"])
        if not cidade:
            raise forms.ValidationError("Informe a cidade.")
        return cidade

    def clean_valor_km(self):
        valor = self.cleaned_data["valor_km"]
        if valor <= 0:
            raise forms.ValidationError("O valor do km precisa ser maior que zero.")
        return valor

    def clean_limite_por_pedido(self):
        limite = self.cleaned_data["limite_por_pedido"]
        if limite is not None and limite <= 0:
            raise forms.ValidationError("O limite precisa ser maior que zero. Deixe vazio para não ter limite.")
        return limite

    def clean_cnpj(self):
        cnpj = documentos.comparavel(self.cleaned_data["cnpj"])
        if cnpj and not documentos.cnpj_valido(cnpj):
            raise forms.ValidationError("CNPJ inválido. Confira os números.")
        return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}" if cnpj else ""

    def clean(self):
        dados = super().clean()
        if dados.get("nota_aceita") in ("EMPRESA", "AMBOS") and dados.get("cnpj") == "":
            self.add_error("cnpj", "Informe o CNPJ que deve estar na nota.")
        return dados

    def clean_novo_logo(self):
        arquivo = self.cleaned_data["novo_logo"]
        return empresa.preparar_logo(arquivo) if arquivo else None

    def save(self, commit=True):
        if self.cleaned_data["novo_logo"]:
            self.instance.logo = self.cleaned_data["novo_logo"]
        elif self.cleaned_data["tirar_logo"]:
            self.instance.logo = None
        return super().save(commit)


class Recado(forms.CharField):
    def to_python(self, valor):
        """O navegador conta a quebra de linha como um caractere e envia dois."""
        return super().to_python(valor).replace("\r\n", "\n")


class PedidoDoSiteForm(forms.Form):
    """Quem ainda não é cliente e quer falar com a Reeflua."""

    nome = forms.CharField(
        label="Seu nome", max_length=100, widget=forms.TextInput(attrs={"autocomplete": "name"}),
        error_messages={"required": "Escreva o seu nome."},
    )
    email = EmailQueRecebe(
        label="E-mail de trabalho", max_length=150, widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={
            "required": "Escreva o seu e-mail.", "invalid": "Informe um e-mail válido, como nome@empresa.com.br.",
        },
    )
    empresa = forms.CharField(
        label="Empresa ou organização", max_length=150, widget=forms.TextInput(attrs={"autocomplete": "organization"}),
        error_messages={"required": "Escreva o nome da empresa."},
    )
    telefone = forms.CharField(
        label="Telefone", max_length=30, required=False, widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"})
    )
    recado = Recado(
        label="Quer contar algo?", max_length=1000, required=False, widget=forms.Textarea(attrs={"rows": 3})
    )
    # Fica escondido: só um robô preenche. Quem cair aqui por engano lê o erro, em vez de um falso "recebido".
    confirmacao = forms.CharField(required=False, widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}))

    def _visivel(self, campo):
        """Uma linha só, com alguma letra: o texto vai num e-mail em que cada linha é um campo."""
        texto = nome_visivel(self.cleaned_data.get(campo))
        if not texto:
            raise forms.ValidationError(self.fields[campo].error_messages["required"])
        return texto

    def clean_nome(self):
        return self._visivel("nome")

    def clean_empresa(self):
        return self._visivel("empresa")

    def clean_telefone(self):
        return " ".join(self.cleaned_data["telefone"].split())

    def clean(self):
        if self.cleaned_data.get("confirmacao"):
            raise forms.ValidationError("Não conseguimos enviar. Recarregue a página e preencha de novo.")
        return super().clean()

    def para_o_email(self):
        """Pares de rótulo e valor, na ordem em que aparecem na tela. O recado vai por último, porque pode ter várias linhas."""
        nomes = [n for n in self.fields if n not in ("confirmacao", "recado")]
        return [(self.fields[n].label, self._mostrar(n)) for n in nomes] + [("Recado", self.cleaned_data["recado"])]

    def _mostrar(self, nome):
        valor = self.cleaned_data[nome]
        return dict(self.fields[nome].choices).get(valor, valor) if hasattr(self.fields[nome], "choices") else valor


class PedidoAssinaturaForm(PedidoDoSiteForm):
    plano = forms.ChoiceField(
        label="Plano",
        choices=[(p.codigo, f"{p.nome} ({p.tamanho.lower()})") for p in site.PLANOS],
        widget=forms.RadioSelect,
        error_messages={"required": "Escolha um plano. Dá para mudar depois, na conversa."},
    )
    field_order = ["plano", "nome", "email", "empresa", "telefone", "recado", "confirmacao"]


class PedidoDemonstracaoForm(PedidoDoSiteForm):
    pessoas = forms.ChoiceField(
        label="Número de pessoas na equipe",
        choices=[("", "Escolha"), *((t, t) for t in site.TAMANHOS)],
        error_messages={"required": "Escolha o número de pessoas."},
    )
    field_order = ["nome", "email", "empresa", "pessoas", "telefone", "recado", "confirmacao"]
