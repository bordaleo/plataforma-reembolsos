# Reeflua

Sistema web desenvolvido para digitalizar o processo de solicitação, aprovação e acompanhamento de reembolsos corporativos.

A solução centraliza o fluxo de despesas, permitindo solicitações, aprovações em dois níveis, assinatura eletrônica, geração de documentos e acompanhamento dos pagamentos.

## Sobre o projeto

O projeto surgiu a partir da necessidade de substituir um processo que dependia de controles manuais e troca de documentos por uma solução centralizada e rastreável.

Atuei na construção técnica da plataforma, desde o entendimento dos requisitos e regras do processo até o desenvolvimento, integrações e disponibilização da aplicação.

## Telas

| Início | Dashboard |
|---|---|
| ![Tela inicial da Reeflua](docs/telas/inicio.webp) | ![Dashboard de reembolsos, com dados fictícios](docs/telas/dashboard.webp) |

## Funcionalidades

* Solicitação de reembolsos com despesas, centro de custo, código orçamentário e comprovantes
* Fluxo de aprovação em dois níveis
* Registro de motivos de rejeição
* Assinatura eletrônica no próprio sistema, com comprovante no PDF (DocuSign opcional)
* Geração automática de documentos em PDF
* Cadastro de dados para pagamento via PIX ou transferência
* Dashboard gerencial para acompanhamento das solicitações
* Exportação de relatórios
* Upload e armazenamento de anexos em Amazon S3
* Autenticação, recuperação de senha e controle de acesso

## Stack

**Backend**

* Python
* Django 5
* PostgreSQL
* Gunicorn

**Integrações e serviços**

* DocuSign REST API (opcional)
* Amazon S3
* Boto3

**Documentos e relatórios**

* ReportLab
* pypdf
* python-pptx
* Chart.js 4.4.0 (licença MIT), guardado em `intra/static/js/externos/`. É o arquivo `dist/chart.umd.js` publicado pelo projeto, sem a última linha, que aponta para um mapa que não usamos. Nenhuma tela carrega arquivo de outro site

**Deploy**

* Render
* WhiteNoise

## Arquitetura

A aplicação foi estruturada em Django, separando as configurações do projeto da aplicação principal e mantendo integrações e responsabilidades específicas organizadas em módulos.

```text
reeflua/
├── base/                       # Configurações e URLs do projeto
├── intra/                      # Aplicação principal
│   ├── models.py               # Modelos e dados
│   ├── urls.py                 # Endereço de cada tela
│   ├── views/                  # Telas, uma parte por assunto (acesso, listas, aprovação, pagamento...)
│   ├── permissao.py            # Quem pode ver e decidir
│   ├── situacao.py             # Situação de cada pedido
│   ├── carga.py                # Pessoas, programas e códigos por planilha
│   ├── convites.py             # Link com prazo para a pessoa cadastrada criar a senha
│   ├── exportacao.py           # Planilha e arquivos abertos, para a saída do cliente
│   ├── filtros.py              # Filtros do dashboard, das listas e da exportação
│   ├── painel.py               # Números do dashboard, usados na tela e nas exportações
│   ├── contador.py             # O que foi pago no período, em planilha para o contador
│   ├── relatorio_projeto.py    # Relatório de um projeto em PDF, com os comprovantes
│   ├── formulario.py           # Leitura e gravação do formulário de reembolso
│   ├── catalogo.py             # Programas, tipos de despesa e códigos
│   ├── empresa.py              # Nome, logo, cor e regras da empresa
│   ├── site.py                 # Site de apresentação: planos e pedidos de quem ainda não é cliente
│   ├── emails.py               # E-mails de cada etapa
│   ├── pedido_assinatura.py    # O que acontece depois do pagamento
│   ├── forms.py                # Formulários e validações
│   ├── lembretes.py            # E-mails que saem com o passar do tempo
│   ├── assinaturas.py          # Assinatura no próprio sistema
│   ├── docusign_integration.py # Integração com DocuSign
│   ├── comprovantes.py         # Quais arquivos são aceitos e como entram no documento
│   ├── nota.py                 # Leitura do XML da nota fiscal, para preencher a despesa
│   ├── repetidos.py            # O mesmo comprovante em mais de uma despesa
│   ├── pdf_reembolso.py        # Geração de documentos
│   └── templates/              # Interface
├── api_docu.py                 # Utilitário de autenticação DocuSign
├── requirements.txt
├── Procfile
└── .env.example
```

## Decisões técnicas

### Site de apresentação

Pronto, mas desligado. Com `SITE_ATIVO=True`, quem não entrou vê o site no endereço principal: apresentação, planos, pedido de contratação e pedido de demonstração. Quem já entrou continua na tela inicial. Sem a variável, o endereço principal leva ao login e as páginas do site respondem 404. É para a instalação da própria Reeflua, não para a de um cliente.

Os pedidos vão por e-mail a `SITE_EMAIL`, com o visitante no "Responder para". O site não cria conta nem cobra. O limite é de 5 pedidos por e-mail e 60 no total por hora. Sem esse endereço, ou com `DEMO=True`, que não manda e-mail, o formulário dá lugar ao WhatsApp, com a mensagem e o plano prontos, e ao endereço de `SITE_EMAIL`, se houver. Nomes, tamanhos e preços dos planos ficam em `intra/site.py`.

Com `SITE_WHATSAPP` (55, DDD e número), as páginas do site ganham o botão que abre a conversa no WhatsApp com uma mensagem pronta. É o link comum do WhatsApp: o site não manda mensagem nem guarda nada. Sem a variável, o botão não aparece.

### Personalização por empresa

Pronta, mas desligada. Com `PERSONALIZACAO_ATIVA=True`, o financeiro ganha a tela Configurações para definir nome, logo e cor (telas, e-mails e PDF), dizer a cidade que sai no PDF e trocar as regras: se pode aprovar o próprio pedido, se as duas aprovações precisam ser de pessoas diferentes, o limite por pedido, o valor do km e em nome de quem a nota deve estar. Cada troca de regra fica registrada com quem trocou. Pedido já enviado continua com o valor do km que tinha. Sem a variável, a tela não existe e tudo segue o padrão, mesmo com uma configuração já gravada. A mesma tela mostra quantas pessoas enviaram pedido em cada mês.

### Despesas por pedido

Cada pedido aceita até 100 despesas. A tela não deixa pôr outra e diz para abrir um novo pedido, e o servidor recusa com a mesma frase, no envio, no rascunho, no reenvio e em Modificar. Pedido antigo que já tem mais continua editável, mas não cresce. O número é `MAIS_DESPESAS`, em `intra/formulario.py`; quem mudar confere também `DATA_UPLOAD_MAX_NUMBER_FILES` e `DATA_UPLOAD_MAX_NUMBER_FIELDS`, em `base/settings.py`.

Os comprovantes de um pedido podem somar até 60 MB, os novos mais os que já estavam nele. A tela diz o limite, e o servidor recusa nos mesmos quatro lugares. Pedido antigo que já passa disso continua editável, mas não cresce, e o documento dele é gerado do mesmo jeito. O número é `MAIOR_PEDIDO_MB`, em `intra/comprovantes.py`. Quem aumentar confere a memória do servidor e, na instalação própria, `client_max_body_size` em `instalar/reeflua.sh` (250 MB), que precisa ficar acima dele para o aviso chegar.

### Limite por tipo de despesa

Em Catálogo de despesas, o financeiro pode dar a cada tipo um limite, que vale para cada despesa e não para a soma. A tela avisa e o servidor recusa o envio. Tipo que não está no catálogo também é recusado no envio; o pedido já enviado pode manter o que tinha. Em Modificar, o financeiro também não passa do limite, mas uma despesa que já estava acima pode ficar como está ou diminuir. A troca do limite fica registrada com quem trocou, no painel (`/admin/`) e em Configurações.

Para voltar à versão anterior ao limite, tire o sistema do ar e rode antes `python manage.py migrate intra 0054`, que apaga os limites. A versão anterior funciona com o banco como está, mas, sem o comando, as cópias de segurança feitas por ela não se restauram.

### Planilha para o contador

No dashboard, o financeiro exporta o que foi pago num período, pela data do pagamento: a soma por código do orçamento e uma linha por despesa. Entram os pedidos concluídos e os pagos que ainda esperam assinatura. Quando a soma das despesas de um pedido antigo não dá o total dele, sai uma linha com a diferença. Pedido antigo sem a data do pagamento só entra na exportação sem datas, e a planilha diz quantos ficaram de fora. Diz também se há pagamento agendado para o período que o sistema ainda não registrou: confira em Últimos reembolsos e exporte de novo.

### Leitura da nota

Ao escolher um comprovante em XML, a tela preenche o valor, a data e o emitente que estiverem escritos na nota, sempre só nos campos vazios. Não usa inteligência artificial nem consulta outro serviço. Foto e PDF são aceitos como comprovante, mas não são lidos. O XML aceito é o de NF-e, NFC-e e NFS-e (padrão nacional e ABRASF), uma nota por arquivo. No documento do pedido, ele aparece numa página montada com os dados da nota.

A versão anterior não mostra no documento o comprovante em XML: no lugar dele, sai uma página que diz isso, e o arquivo continua guardado.

### Comprovante repetido

O sistema guarda de cada comprovante enviado o SHA-256 do arquivo e, quando ele é o XML de uma nota, a chave dela. Com isso avisa quem decide quando o mesmo arquivo está em mais de uma despesa. Se só a nota é a mesma, em outro XML, o aviso diz isso. Quem pede é avisado ao escolher um arquivo que já está em outro pedido enviado. Rascunhos e pedidos rejeitados não contam. É só um aviso: nada é bloqueado. Outra foto ou outro PDF da mesma nota não é reconhecido, e os comprovantes enviados antes desta versão não entram na comparação.

Para voltar à versão anterior, tire o sistema do ar e rode antes `python manage.py migrate intra 0055`, que apaga essas marcas. A versão anterior funciona com o banco como está, mas, sem o comando, as cópias de segurança feitas por ela não se restauram.

### Nota no CNPJ da empresa ou no CPF da pessoa

Com a personalização ligada, a empresa escolhe em Configurações em nome de quem aceita a nota. O formulário diz isso a quem pede, e quem pede e quem decide são avisados quando a nota está em nome de outro ou sem nome. É só um aviso. Só a nota em XML é conferida; foto e PDF, não. De cada despesa fica guardada só a conclusão, e não o CPF que está na nota. Junto fica a regra com que ela foi feita: quando a regra muda, ou o CNPJ passa a ser o de outra empresa, o aviso deixa de aparecer. A conclusão é apagada quando o CPF do pedido muda e a regra depende dele.

Para voltar à versão anterior, tire o sistema do ar e rode antes `python manage.py migrate intra 0056`, que apaga a regra, o CNPJ e as conclusões. A versão anterior funciona com o banco como está, mas, sem o comando, as cópias de segurança feitas por ela não se restauram.

### Chave da Carteira Digital

Quem escolhe Carteira Digital informa uma chave (e-mail, CPF ou telefone) de até 100 letras. O número da conta nos outros bancos continua com até 30.

Para voltar à versão anterior, tire o sistema do ar e rode antes `python manage.py migrate intra 0057`. O comando não apaga nem corta nenhuma chave. A versão anterior mostra inteira a que tem mais de 30 letras, na tela e no documento, mas não a aceita ao enviar ou modificar um pedido nem ao salvar o cadastro. Sem o comando, as cópias de segurança feitas por ela não se restauram.

### Assinatura eletrônica

Quando o pedido é pago, o PDF é guardado como está. Solicitante e gestor leem e confirmam com a senha. Cada assinatura registra nome, e-mail, data, IP, declaração aceita e a impressão digital (SHA-256) do arquivo. O PDF final ganha uma página de comprovante. Se o pedido mudar, as assinaturas deixam de valer e são pedidas de novo. Isso vale também no DocuSign: o envelope antigo é cancelado e vai outro. Lá, se quem falta assinar trocar de e-mail, as listas avisam, e o financeiro usa **Pedir assinatura** para cancelar o envelope e mandar outro. O pagamento não muda, e quem já tinha assinado assina de novo. Se o DocuSign disser que o envelope não existe, a plataforma confere se a conta configurada abre. Se abrir, **Pedir assinatura** pede uma confirmação antes de criar outro documento, e o histórico guarda quem confirmou. Se não abrir, nada muda: confira as variáveis `DOCUSIGN_*`.

Quem ainda não assinou vê o aviso na tela de início e recebe um lembrete por e-mail a cada 7 dias, até 60 dias depois do registro do pagamento. O sistema confere isso nas [tarefas de todo dia](#tarefas-de-todo-dia) e quando alguém abre a tela de início, no máximo uma vez por hora: sem o agendamento, se ninguém entrar, os lembretes esperam. Com o DocuSign, a plataforma não manda lembrete: ligue os dele na conta de lá.

Pedido pago não muda de valor: é preciso desfazer o pagamento e salvar antes.

Para usar o DocuSign, defina `ASSINATURA_PROVEDOR=docusign`. Essa integração usa autenticação JWT e assinatura RS256.

As credenciais e a chave privada são mantidas em variáveis de ambiente, evitando o armazenamento de informações sensíveis no código.

### Bloqueio de senhas

* Dez senhas erradas na mesma conta, pelo e-mail ou pelo nome de usuário: 15 minutos de espera.
* A mesma senha errada em dez contas diferentes, em 24 horas: ninguém mais entra com essa senha até completar o prazo. Solicitantes e gestores criam outra pelo link do e-mail. O financeiro pede ao administrador. Se o próprio administrador ficar de fora, troque a senha dele no servidor: `python manage.py changepassword usuario`.
* Na demonstração vale só o primeiro limite, porque todas as contas têm a mesma senha.

### Primeiro acesso

Qualquer e-mail pode criar conta, e ela começa como solicitante. Para ninguém usar a tela para mandar e-mail a estranhos, há um teto de contas novas sem senha por hora (`CADASTROS_POR_HORA`, padrão 100). Acima dele, nada é enviado, o log registra e o financeiro vê um aviso no Início e em Gestão de cadastros por um dia. Recuperar a senha de quem já tem conta não entra no teto, nem o primeiro acesso de quem já está autorizado em Gestores. O convite que o financeiro manda também não. Se muita gente for se cadastrar sozinha no mesmo dia, aumente o número.

Quem o financeiro cadastra, na tela ou por planilha, recebe um **convite** com um link de 7 dias para criar a senha (`intra/convites.py`). Saem até 300 por dia, porque os serviços de e-mail têm limite: o resto fica na fila, e quem manda é `tarefas_do_dia` ou o botão em Gestão de cadastros. Endereço que o servidor diz que não existe aparece na lista para ser corrigido; servidor fora do ar, limite atingido ou recusa sem esse motivo só devolve o convite à fila, e três seguidas param o lote. A planilha aceita até 1.000 linhas por aba e só acrescenta: não muda nem apaga o que existe.

A tela responde na hora e com o mesmo texto para todos, sem dizer se o e-mail saiu: a busca da conta e o envio vêm depois, em segundo plano (`intra/segundo_plano.py`). Se o correio falhar, o erro vai para o log e a tentativa não conta no limite.

### Contas de administrador e do financeiro

O financeiro troca o e-mail e a senha de solicitantes e gestores em Gestão de cadastros. Nas contas de administradores e de outras pessoas do financeiro, não: a própria pessoa troca a senha em Meu perfil, e o administrador troca a senha ou o e-mail no painel (`/admin/`), e o nome de usuário que era o e-mail acompanha a troca. Para trocar o próprio e-mail, a pessoa do financeiro confirma com a senha atual. Quem é administrador e não é do financeiro também pode criar senha nova pelo link do e-mail; quem é do financeiro, não.

O papel de gestor é tirado na tela Gestores, que também cancela a autorização do e-mail e devolve os pedidos. O painel não o tira. Quando o e-mail de um gestor muda, em Gestão de cadastros ou no painel, a autorização e os pedidos ainda não pagos passam para o e-mail novo, e o antigo deixa de valer. Se o novo já foi recusado em Gestores, a troca pede que ele seja autorizado antes. Quem é só do financeiro não troca para um e-mail autorizado como gestor. Apagar a conta, na plataforma ou no painel, tira a autorização do e-mail.

Na Carteira Digital, a chave (e-mail, CPF ou telefone com DDD, até 100 letras) fica no lugar do número da conta, no cadastro e no pedido. Ao atualizar uma instalação que já usava essa opção, confirme com cada pessoa se o que aparece em Chave é mesmo a chave: um número de conta com 10 dígitos ou mais passa por telefone.

Quem escolhe o banco Outro precisa dizer o nome dele. O cadastro antigo que só tem a palavra Outro continua valendo, e o nome é pedido quando alguém salvar os dados de pagamento. O pedido antigo segue para aprovação e pagamento, e o financeiro pode modificá-lo sem dizer o nome; num pedido novo ou reenviado, o nome é obrigatório.

Também não mudam no painel: os dados de pagamento do cadastro (Gestão de cadastros, que confere e registra), o nome e a exclusão de programas (Catálogo de despesas, que cuida dos códigos e dos pedidos) e o código de um tipo de despesa já criado.

Quem é só do financeiro não pode ser autorizado como gestor. Quem tem os dois papéis vê duas filas em Aprovar reembolsos, uma para cada papel. O gestor decide mesmo sem ter preenchido os dados bancários; para pedir reembolso e para assinar, a plataforma pede o cadastro completo.

Para quem mexer no código: as telas, a exclusão de dados e o painel, ao apagar uma conta ou mudar o e-mail, travam na mesma ordem, primeiro a lista de gestores (`gestores.travar`), depois o pedido e por último as contas (`pessoas.segurar`). Em outra ordem, duas pessoas podem ficar esperando uma pela outra.

Cada troca de senha, e-mail ou dados de pagamento feita pelo financeiro na conta de outra pessoa, e a do próprio e-mail, fica registrada (quem, de quem e quando, sem os valores), e a plataforma avisa a dona da conta por e-mail. Se o e-mail não sair, a tela diz ao financeiro para contar à pessoa. Na demonstração, o aviso não é enviado, e ninguém troca senha nem e-mail, porque as contas são de todos. Trocar a senha encerra as sessões abertas dela. Ao dar a alguém o papel de administrador ou do financeiro, confira o e-mail e defina uma senha nova: a antiga pode ter sido escolhida por outra pessoa.

### Código do celular

Segundo fator de login: depois da senha, a pessoa digita seis números de um aplicativo autenticador. Cada um liga o seu em Meu perfil. Com `PERSONALIZACAO_ATIVA`, a empresa pode exigir do financeiro e dos administradores, em Configurações: quem ainda não tem cadastra ao entrar. Vale na entrada pela tela e pelo painel (`/admin/`). Quem já está com a conta aberta continua até sair; trocar a senha encerra as sessões abertas.

* Ao ligar, aparecem dez códigos de reserva, que entram uma vez cada.
* Quinze códigos errados: 24 horas de espera para o aplicativo. Os códigos de reserva continuam valendo. Criar senha nova não zera a contagem nem dispensa o código.
* **Celular perdido, sem códigos de reserva**: o financeiro desliga o código de solicitantes e gestores em Gestão de cadastros. O das contas do financeiro e de administradores, o administrador desliga no painel, em Códigos do celular. Se o próprio administrador ficou de fora: `python manage.py tirar_codigo_do_celular usuario`, com o nome de usuário ou o e-mail. Se servir para mais de uma conta, o comando mostra o número de cada uma: rode com `--numero 12`. Confirme antes que é a própria pessoa: depois disso, a conta abre só com a senha.
* Ligar, desligar e usar código de reserva ficam registrados. Ligar e desligar avisam a pessoa por e-mail, menos pelo comando do servidor.
* O segredo e os códigos de reserva ficam cifrados com `DADOS_CHAVE`. Sem ela, ninguém com o código ligado entra: tire o do administrador com o comando acima e os outros no painel. O relógio do servidor precisa estar certo.
* Na demonstração fica desligado, porque as contas são de todos.

Para voltar à versão anterior ao código do celular, tire o sistema do ar e rode antes `python manage.py migrate intra 0051`: isso apaga os códigos ligados e a exigência, e todos entram só com a senha. Sem o comando, a versão anterior dá erro ao apagar a conta de quem ligou. Rode em seguida `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes. As voltas a versões mais antigas, em [Atualizar](#atualizar-um-sistema-em-uso-para-a-versão-com-dados-cifrados), apagam isso também.

### Dados pessoais (LGPD)

* **CPF, chave PIX, agência e conta cifrados no banco**, com a chave em `DADOS_CHAVE` (obrigatória para publicar). Guarde uma cópia dela fora do servidor: sem a chave, esses dados não voltam. Para trocar, ponha a nova na frente (`nova,antiga`), tire o sistema do ar, rode `python manage.py trocar_chave` e só depois tire a antiga.
* **Comprovantes e documentos cifrados no disco ou no S3**, com a mesma `DADOS_CHAVE`: sem ela, não abrem. Enquanto um com mais de 2,5 MB é lido, uma cópia dele, sem cifra, fica num arquivo temporário do servidor, que some em seguida. O mesmo vale para a cópia dos dados de uma pessoa que passe de 10 MB. Os gravados por versões anteriores continuam abrindo, e `python manage.py trocar_chave` cifra todos eles. Rode com o sistema fora do ar e no mesmo servidor, ou com as mesmas variáveis: ele precisa alcançar os arquivos, e não só o banco. Pode ser repetido: continua de onde parou. Se algum comprovante em uso não for achado ou não abrir, ele diz quais e termina com erro: não tire a chave antiga. Se eles se perderam de vez, use `--aceitar-perdidos` com a quantidade. Os PDFs baixados da plataforma, os enviados ao DocuSign e a política da empresa não são cifrados.
* **Registro de consultas**: quando alguém abre esses dados de outra pessoa dentro da plataforma, ela guarda quem, onde e quando. O financeiro vê o registro no cadastro da pessoa. Quem abre o documento pelo e-mail do DocuSign aparece só no histórico do DocuSign, e comprovantes enviados não entram no registro.
* **Aviso de privacidade** público em `/privacidade/`. Preencha `PRIVACIDADE_CONTATO` e revise o texto com a sua empresa antes de usar.
* **Meus dados e privacidade**: cada pessoa baixa uma cópia, corrige o cadastro e pede a exclusão.
* **Exclusão**: o financeiro confirma com a senha em Gestão de cadastros. Apaga cadastro, dados bancários e pedidos nunca pagos. Pedidos pagos, ou que já estiveram pagos, ficam até o fim do prazo de guarda.
* **Prazo de guarda**: `PRAZO_GUARDA_ANOS` (padrão 5, mínimo 1; confirme com a contabilidade) vale para os pedidos pagos e conta da conclusão ou, se faltou assinatura, da data do pagamento, mesmo que o pedido mude depois. O pago sem essas datas, de versões antigas, não é apagado: o comando o mostra à parte. O rejeitado que nunca foi pago vence 1 ano depois da rejeição, ou do último registro no histórico. O rascunho nunca pago que ninguém salva há 1 ano vence 30 dias depois do aviso a quem o fez, por e-mail e em Meus reembolsos; se o aviso não sair, ele fica. O sistema confere os avisos nas [tarefas de todo dia](#tarefas-de-todo-dia) e quando alguém abre a tela de início, no máximo uma vez por hora. `python manage.py limpar_dados` mostra o que venceu, com o número de cada pedido, e `--confirmar` apaga. Nada do que venceu é apagado sozinho, a não ser com `LIMPEZA_AUTOMATICA=True` em `tarefas_do_dia`. O comprovante que a pessoa ou o financeiro troca ou tira de um pedido é apagado na hora.
* **Pedidos excluídos**: quando o financeiro ou o administrador exclui um pedido, ou a conta de quem o fez é excluída, fica registrado quem excluiu, qual, de quem, o valor, a situação e quando. O registro aparece no cadastro da pessoa e no painel de administração.

Cópias no DocuSign e as que o servidor fizer do banco não são apagadas por aqui. As de `copiar_dados` saem depois de `COPIA_DIAS` dias, quando houver uma nova completa, e até lá guardam o que foi apagado. O envelope que ainda espera assinatura é cancelado quando o pedido é apagado; se o DocuSign não cancelar, o comando diz qual é.

### Armazenamento de arquivos

Os comprovantes ficam no S3, com `AWS_STORAGE_BUCKET_NAME` e as duas chaves da AWS, ou na pasta de `ARQUIVOS_PASTA`. No seu computador, sem nenhuma delas, vão para a pasta `media`, dentro do código. Com as duas chaves e sem o bucket, só a cópia de segurança pode ir ao S3, e os comprovantes ficam na pasta. Se o S3 responder tudo muito devagar, uma página com vários comprovantes pode chegar perto do limite de 60 segundos do servidor.

### Tarefas de todo dia

`python manage.py tarefas_do_dia` faz o que não pode depender de alguém abrir uma tela. Agende-o no servidor, uma vez por dia, com as mesmas variáveis do sistema:

1. marca como pagos os pedidos cuja data programada chegou e pede as assinaturas. Se rodar com atraso, a data do pagamento é a programada;
2. pede de novo, por 7 dias, as assinaturas que não foram pedidas no pagamento. Com o DocuSign, só aponta quais são, por 60 dias: o envelope pode ter sido criado sem a resposta chegar. Confira lá e peça na tela;
3. com as chaves do DocuSign definidas, pergunta a ele por até 100 envelopes em aberto e conclui os pedidos que todos assinaram, com a data da última assinatura. Se ele não responde três vezes seguidas, para e continua no dia seguinte. O envelope recusado, cancelado, vencido ou que não existe mais na conta é contado ao financeiro por e-mail, uma vez;
4. manda os lembretes de assinatura e os avisos de rascunho parado;
5. manda os convites que estão na fila;
6. faz a cópia de segurança, se `COPIA_CHAVE` e `COPIA_DESTINO` estiverem definidas;
7. diz quantos pedidos passaram do prazo de guarda. Só com `LIMPEZA_AUTOMATICA=True`, e só se esta mesma execução fez uma cópia completa, ele os apaga. Os arquivos que nenhum pedido usa não entram em cópia nenhuma: ele só diz quantos são, e quem os apaga é `limpar_dados --confirmar`;
8. apaga as sessões vencidas.

Se uma tarefa falha, as outras rodam, menos a limpeza sem cópia, e o comando termina com erro. Faça o agendador avisar. Rodar de novo no mesmo dia não repete pagamento nem e-mail que saiu, mas faz outra cópia, que ocupa espaço. Os links dos e-mails usam o primeiro endereço `https://` com nome de `DJANGO_CSRF_TRUSTED_ORIGINS` ou, sem ela, de `DJANGO_ALLOWED_HOSTS`; sem nenhum nome, um IP. O da própria máquina não serve.

Sem o agendamento, o sistema continua como antes: confere os pagamentos quando alguém abre as listas do financeiro, e os lembretes, a tela de início.

### Saúde do sistema

`/saude/` responde `ok`, ou `com problema` com o código 503, sem login e sem dizer o motivo. Aponte para ele um serviço de vigia que avise quando a resposta não for 200 ou demorar. É problema:

* o banco não responder;
* a última execução de alguma tarefa de todo dia ter falhado. Não conta o que só depende de alguém, como um endereço de e-mail recusado ou um pedido de quem saiu: o comando termina com erro e cita os números, mas `/saude/` continua `ok`;
* `tarefas_do_dia` não terminar há mais de 30 horas. Se nunca rodou, `/saude/` não reclama, e o painel avisa;
* o servidor de e-mail não responder, ou recusar o remetente ou a mensagem, no último envio. Se ele não responde ou recusa o remetente, o teste que `tarefas_do_dia` faz, sem mandar nada, também acusa. Acusa ainda a falta de remetente: `DEFAULT_FROM_EMAIL` vazia quando `EMAIL_HOST_USER` está preenchida e não é um endereço de e-mail. Com as duas vazias, não acusa: o envio conta como não configurado.

Com o DocuSign, se ele responder que todos os envelopes consultados não existem, ou recusar todos, `/saude/` não acusa falha: confira se a conta configurada é a certa.

Os detalhes ficam no painel administrativo, só para o superusuário: **Saúde do sistema**, com o último resultado de cada tarefa, e **Erros do sistema**, com o tipo e o lugar no código. O texto do erro não é guardado, porque pode ter dado de pessoas. As vezes são um mínimo: repetições no mesmo minuto podem não entrar. Apagar um erro da lista é dizer que foi resolvido.

Com `AVISO_DE_ERRO_EMAIL`, cada erro novo manda um e-mail, uma vez só. O mesmo erro avisa de novo se voltar depois de 7 dias sem acontecer ou depois de apagado da lista. Em 24 horas saem no máximo 10 avisos, sem contar os de erros apagados da lista; o décimo diz que, até abrir vaga, os próximos só aparecem no painel. Se o banco não aceitar guardar o erro, sai no máximo um aviso por hora de cada processo do servidor. Se o servidor de e-mail estiver fora, nenhum aviso sai: por isso o vigia precisa ser um serviço de fora.

No log do servidor, os erros aparecem com o lugar e o tipo, sem o texto. As mensagens do DocuSign ainda trazem a resposta dele.

### Cópia de segurança

`python manage.py copiar_dados` junta o banco e os arquivos num arquivo só, cifrado com `COPIA_CHAVE`, grava em `COPIA_DESTINO`, lê de volta para conferir e apaga as cópias com mais de `COPIA_DIAS` dias (padrão 30). As sessões abertas não entram. Para rodar sozinho todo dia, veja [Tarefas de todo dia](#tarefas-de-todo-dia). Cada cópia leva todos os arquivos de novo; conte com esse espaço.

Se algum comprovante não for achado ou não abrir com `DADOS_CHAVE`, a cópia é feita sem ele, o comando termina com erro e nenhuma cópia antiga é apagada, porque ele pode estar nela. Se ele se perdeu de vez, use `--aceitar-faltando` com a quantidade já perdida. O número não diz quais: leia no aviso os que faltam, e baixe o número quando um pedido desses for excluído, senão outra perda passa sem erro. O comando também termina com erro se não conseguir apagar as vencidas. Faça o agendador avisar quando houver erro.

Defina `COPIA_CHAVE`, `COPIA_DESTINO` e `COPIA_DIAS` também no servidor do sistema, mesmo que a cópia rode em outro lugar: é daí que o aviso de privacidade tira o prazo.

Guarde fora do servidor `COPIA_CHAVE` e `DADOS_CHAVE`, longe das cópias: guardadas só nele, somem junto com ele. Cada cópia leva a marca das chaves em uso naquele dia, e o comando diz qual falta. Sem a primeira, a cópia não abre; sem a segunda, CPF, PIX e contas não voltam. Comprovantes e documentos voltam só com a primeira: dentro da cópia, é ela que os protege. Ao trocar uma delas, guarde a antiga enquanto houver cópia feita com ela.

Para restaurar:

1. Tire o sistema do ar e pare o agendador de `tarefas_do_dia` ou de `copiar_dados`, para ele não copiar o banco ainda vazio.
2. Prepare um banco vazio, com a mesma versão do sistema do dia da cópia, e rode só `python manage.py migrate`. Não crie contas, cadastros nem configurações: o comando recusa um banco que já tenha dados. Os tipos de despesa e grupos que as migrações criam são trocados pelos da cópia.
3. `python manage.py restaurar_dados` lista as cópias. `python manage.py restaurar_dados <cópia>` abre uma, lê tudo e diz se está inteira, sem gravar nada.
4. `python manage.py restaurar_dados <cópia> --confirmar` restaura. Rode um por vez: dois ao mesmo tempo podem apagar os arquivos um do outro. Se algo falhar, nada fica gravado, e o comando avisa se não conseguiu apagar algum arquivo; só se a conexão com o banco cair bem no fim o comando avisa que não sabe, e o que fazer. Se o lugar dos arquivos já tem comprovantes da cópia, o comando para; na volta definitiva, use também `--usar-arquivos-que-ja-estao`: o igual fica, e o diferente ainda faz parar. Se algum não abre com `DADOS_CHAVE`, o comando lista quais são. Se a cópia é de uma versão anterior à que cifra os comprovantes e os arquivos no lugar já estão cifrados, ela não os reconhece: restaure num lugar vazio ou rode antes `python manage.py decifrar_arquivos` com a versão nova.
5. O que aconteceu depois da cópia não está nela. Antes de abrir às pessoas:
   - Exclua de novo as contas e os pedidos excluídos depois dela. O log do servidor guarda só os números, em linhas como "Excluído: conta 12" e "Excluído: pedido 34"; no sistema restaurado, o painel administrativo mostra quem é a conta com aquele número. Se o banco antigo ainda abrir, os pedidos estão também em "Pedidos excluídos", no painel dele. **Se nem o log nem o banco antigo existem mais, o sistema não tem como saber quem saiu**: procure nos e-mails e pergunte a quem administra e ao financeiro. Copiar todo dia limita isso a um dia; guarde o log fora do servidor.
   - Os comprovantes enviados depois dela ainda estão no lugar dos arquivos, mas nenhum pedido os usa. `limpar_dados --confirmar` os apaga: antes de rodar, veja se precisa de algum.
   - Desative de novo quem foi desligado e retire os papéis que tinham sido retirados: contas e acessos voltam como estavam naquele dia, com a senha daquele dia.
   - Os códigos do celular também voltam como naquele dia: o aparelho trocado ou perdido depois da cópia vale de novo, o novo não vale, e os códigos de reserva já usados voltam a valer. Desligue o código de quem trocou de aparelho, desligou o código ou usou um de reserva depois dela, no painel ou com `tirar_codigo_do_celular`, e peça que cadastre de novo.
   - Confira no banco os pagamentos feitos depois dela, que voltam como não pagos. O pagamento que estava agendado volta como "aguardando pagamento", para o sistema não o marcar como pago sozinho; o comando mostra quais são. Lembretes por e-mail podem se repetir.
   - Um link de nova senha enviado nas últimas 24 horas antes de tirar o sistema do ar pode voltar a valer, mesmo já usado. Espere completar 24 horas do último ou, se `DADOS_CHAVE` está definida, troque `DJANGO_SECRET_KEY`.
   - Com DocuSign, confira lá os pedidos enviados ou assinados depois dela: o sistema não os conhece, e pedir de novo cria outro documento.
6. Ligue o sistema e religue o agendador. Todos precisam entrar de novo.

No plano grátis do Render o comando não roda dentro do servidor, e o disco se perde a cada publicação. Rode num servidor ou serviço agendado que alcance o banco e os arquivos, com outro bucket como destino.

Teste a volta de tempos em tempos, porque cópia que nunca foi restaurada não é garantia. Use outro banco **e outro lugar para os arquivos** (outro bucket ou, sem S3, outra pasta do projeto): com o mesmo lugar, excluir um pedido no teste apaga o comprovante verdadeiro. Use também outro `COPIA_DESTINO`, e não agende nada nele. Desligue o e-mail nesse ambiente.

### Saída de um cliente

`python manage.py exportar_dados <pasta>` escreve numa pasta nova tudo o que é da empresa, aberto, para ser usado sem o sistema:

- `dados.xlsx`, com uma aba para cada tabela. Uma tabela nova entra sozinha.
- `comprovantes`, com uma pasta por pedido, e `documentos`, com o original de cada assinatura e o documento assinado. Os que estão no DocuSign são baixados de lá; `--sem-docusign` os deixa de fora e lista quais são.
- `LEIA-ME.txt`, com a quantidade de registros de cada aba e o que não saiu direito: arquivo que não abriu, documento diferente do que foi criado para assinar, dado cifrado danificado. Se houver algum, o comando termina com erro, e o resto está pronto. Texto que não cabe numa célula do Excel sai inteiro na pasta `textos`.

Não vão senhas nem segredos do código do celular. O resultado tem CPF, dados bancários e comprovantes sem proteção: o comando recusa uma pasta dentro do sistema; entregue por um meio seguro e apague do servidor. Num servidor montado pelo roteiro: `sudo reeflua comando acme exportar_dados /srv/reeflua/empresas/acme/saida/tudo`. Ele não apaga nada do sistema. Se for interrompido, sobra a pasta com `.parcial` no fim do nome: apague-a.

### Geração de documentos

Os documentos de reembolso são gerados dinamicamente em PDF, permitindo padronizar os registros utilizados durante o processo de aprovação e assinatura.

## Principais desafios

* Transformar um processo manual em um fluxo digital estruturado
* Implementar um processo de aprovação com diferentes níveis de acesso
* Integrar assinatura eletrônica ao fluxo da aplicação
* Gerenciar documentos e anexos em diferentes ambientes
* Manter informações sensíveis fora do código-fonte
* Disponibilizar a aplicação em ambiente de produção

## Segurança

* Configurações sensíveis armazenadas em variáveis de ambiente
* Credenciais da integração com DocuSign não versionadas
* Chaves privadas mantidas fora do código-fonte
* Separação das configurações de desenvolvimento e produção
* Conexão segura obrigatória no navegador (HSTS, 30 dias; `HSTS_SEGUNDOS` muda ou desliga). Fora do Render, com o HTTPS num servidor à frente, defina `ATRAS_DE_PROXY=True`

## Execução local

### Pré-requisitos

* Python 3.11+
* PostgreSQL (opcional para desenvolvimento)
* Credenciais das integrações necessárias

### Instalação

```bash
git clone https://github.com/bordaleo/reeflua.git
cd reeflua

python -m venv venv
venv\Scripts\activate

pip install -r requirements.txt
```

No seu computador, basta `DJANGO_DEBUG=True` no terminal. Sem ela, o sistema se comporta como publicado e exige as chaves. As outras variáveis estão no `.env.example`; o arquivo `.env` não é lido sozinho.

```powershell
$env:DJANGO_DEBUG="True"   # PowerShell. No cmd: set DJANGO_DEBUG=True. No Linux e no Mac: export DJANGO_DEBUG=True
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

A aplicação estará disponível em:

```text
http://127.0.0.1:8000/
```

A conta criada por `createsuperuser` é do administrador e ainda não abre as telas do financeiro. Entre em `/admin/` com essa conta, abra a conta da pessoa em **Usuários** e, em **Regras de usuários**, adicione **Gestor Administrativo**: pode ser a dela mesma. É quem autoriza gestores, cadastra programas, aprova pelo financeiro e paga.

### Testes

```bash
python manage.py test
```

A cada envio, o GitHub roda os testes em SQLite e PostgreSQL, confere as migrações e procura erros e senhas no código (`.github/workflows/verificar.yml`).

### Publicação

No Render, use `bash build.sh` como comando de build. Ele instala as dependências, reúne os arquivos estáticos e aplica as migrações do banco.

Publicado, o sistema não liga se faltar uma variável sem a qual os dados se perderiam ou ficariam desprotegidos, e a mensagem diz qual é:

* `DJANGO_SECRET_KEY`, `DADOS_CHAVE` e `DATABASE_URL`. Um banco SQLite só vale escrito: `sqlite:///` e o caminho inteiro do arquivo. Se a sua instalação não tinha `DATABASE_URL`, o banco dela é o `db.sqlite3`, dentro do código;
* o lugar dos comprovantes: `AWS_STORAGE_BUCKET_NAME` com as duas chaves da AWS, ou `ARQUIVOS_PASTA`. Se a sua instalação guardava na pasta `media`, dentro do código, escreva em `ARQUIVOS_PASTA` o caminho inteiro dela antes de atualizar. Se ela tinha só parte das três variáveis do S3, os comprovantes também estão na pasta: antes de completá-las, copie tudo para o bucket, com os mesmos caminhos, senão eles deixam de abrir.

Também não liga com uma chave da AWS sem a outra, com o bucket sem as chaves, nem com `EMAIL_USE_TLS`, `PERSONALIZACAO_ATIVA` ou `DEMO` diferentes de `True` e `False`. Vazias, valem `True`, `False` e `False`, nessa ordem. A demonstração (`DEMO=True`) dispensa `DATABASE_URL`, o lugar dos comprovantes e `DADOS_CHAVE`.

Os comprovantes só são abertos pelo sistema, com permissão. No S3, deixe o bucket privado.

Para uma demonstração grátis com dados fictícios, crie um Blueprint no Render a partir do `render.yaml`. As contas são `ana`, `diego` (solicitantes), `bruno` (gestor) e `carla` (financeiro), todas `@empresa.example`. A senha fica na variável `DEMO_SENHA` do serviço.

#### Instalar uma empresa num servidor próprio

`instalar/reeflua.sh` monta tudo num servidor Ubuntu 24.04 (2 GB de memória atendem poucas empresas pequenas). Cada empresa tem usuário do Linux, banco, chaves, arquivos e cópias só dela, e aponta para a versão do código que usa. O roteiro é testado do zero no GitHub quando algo da instalação muda (`instalar/testar.sh`).

1. Crie o servidor, com as portas 80 e 443 abertas, e aponte o endereço da empresa para ele.
2. No servidor, uma vez só:
   ```bash
   git clone https://github.com/bordaleo/reeflua && sudo bash reeflua/instalar/reeflua.sh preparar
   ```
3. Para cada empresa: `sudo reeflua nova acme reembolsos.acme.com.br pessoa@acme.com.br`. O certificado HTTPS é do Let's Encrypt; ao rodar, você aceita os termos dele. Se parar no meio, corrija e repita o mesmo comando: ele continua de onde parou, sem trocar as chaves.
4. Siga a lista que aparece no fim: guardar as chaves fora do servidor, criar a senha do administrador, dar o papel do financeiro no painel (`/admin/`) a ele ou à conta de outra pessoa, preencher o e-mail, mandar as cópias para outro lugar e apontar o vigia.

No dia a dia:

- `sudo reeflua atualizar acme` atualiza só essa empresa, para a versão da `main` ou a que você disser. Ela sai do ar por alguns segundos, com uma cópia do banco antes, e só reabre depois que a versão nova responde. Se a versão nova não funcionar, volta sozinha a de antes, com os mesmos dados. As cópias antes de atualizar ficam em `/srv/reeflua/empresas/acme/antes`: são as três últimas, com os dados cifrados como no banco.
  Quem trabalha é o servidor: se a sua conexão cair, a atualização termina do mesmo jeito. O que aconteceu fica em `/var/log/reeflua/acme.log`.
- `sudo reeflua comando acme <comando>` roda um comando do `manage.py` com as variáveis dela. Para os que pedem o sistema fora do ar: `sudo reeflua fechar acme` antes e `sudo reeflua abrir acme` no fim. Fechada, a empresa continua assim mesmo se o servidor reiniciar, e as tarefas do dia não rodam. Como nas tarefas do dia, o comando só grava em `arquivos`, `copias` e `saida`, dentro de `/srv/reeflua/empresas/acme`.
- `sudo reeflua listar` mostra as empresas, a versão de cada uma, se a página de saúde acusa algum problema e até quando vale o certificado que o nginx está mostrando. As mensagens ficam em `journalctl -u reeflua@acme` e `journalctl -u reeflua-tarefas@acme`.

Sobre as cópias e o próprio roteiro:

- As cópias de segurança saem do servidor de dois jeitos: `COPIA_DESTINO=s3://bucket/pasta`, ou outro disco montado em `/srv/reeflua/empresas/acme/copias`, com dono `rf-acme`. Outra pasta não funciona. Para o S3, preencha também `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` e `AWS_S3_REGION_NAME`, a região desse bucket, e guarde as chaves fora do servidor. Não defina `AWS_STORAGE_BUCKET_NAME`: ela muda o lugar dos comprovantes, e os que já estão no servidor não abririam. Depois de mudar, prove com `sudo systemctl start reeflua-tarefas@acme`.
- Para restaurar uma cópia, `sudo reeflua restaurar acme <cópia>` confere se ela abre. Com `--confirmar`, faz os passos 1 a 4 de "Para restaurar": monta tudo num banco ao lado, com a empresa no ar, e só então fecha a empresa, guarda o banco que estava lá e troca. Se a cópia não servir, nada muda. Se os arquivos da empresa ainda estão no servidor, use também `--usar-arquivos-que-ja-estao`. Para uma cópia feita por uma versão anterior do sistema, comece por `sudo VERSAO=<versão> reeflua restaurar ...`: os dados entram com ela e são atualizados.
- Depois de restaurar, a empresa fica fechada para as pessoas. Para fazer o passo 5 pelas telas, `sudo reeflua abrir acme --so-para <IP>` abre só para o seu endereço na internet; repetir com outro IP troca o liberado. No fim, `sudo reeflua abrir acme` abre a todos e religa as tarefas do dia.
- Se o servidor caiu no meio de uma atualização, a empresa fica fechada. Veja o fim de `/var/log/reeflua/acme.log`. Se a última atualização chegou a "Banco guardado em", use essa cópia, conferindo a data no nome: `sudo reeflua restaurar acme /srv/reeflua/empresas/acme/antes/<arquivo>.dump --confirmar`, e depois `abrir`. Se não chegou, o banco não mudou: basta `abrir`. Uma cópia mais antiga perderia o que foi feito depois dela.
- Se o roteiro disse que o banco não voltou, use a cópia que a mensagem mostra.
- Se o servidor se perdeu, prepare outro e instale a empresa com `reeflua nova`. Em `/etc/reeflua/acme.env`, troque `DADOS_CHAVE` e `COPIA_CHAVE` pelas que você guardou, e `COPIA_DESTINO` pelo lugar das cópias, com as chaves e a região da AWS se for no S3 (ou ponha a cópia em `copias`, com dono `rf-acme`). Depois, restaure.
- Quando `atualizar` avisar que o roteiro mudou, rode o comando que ele mostra: atualizar uma empresa não troca o `reeflua` do servidor.

O certificado se renova sozinho, e o servidor confere se o nginx passou a mostrar o novo. Se não passou, ele reinicia o nginx, menos quando outro programa usa a porta 80 ou 443, porque aí nenhuma empresa voltaria. O que houve fica em `journalctl -t reeflua-certificado`; ninguém recebe e-mail disso, então olhe a data em `sudo reeflua listar`. Use um certificado por empresa: dois no mesmo endereço (RSA e ECDSA) fazem essa conferência falhar.

Servidor montado por uma versão anterior do roteiro precisa de três passos, uma vez:

1. Repita `preparar`, com o comando que `atualizar` mostra. É o que instala a conferência do certificado e as mudanças do próprio `reeflua`.
2. Se a cópia vai para o S3, acrescente em `/etc/reeflua/acme.env` as três linhas `AWS_` citadas acima.
3. Em `/etc/nginx/sites-available/reeflua-acme`, ponha as linhas abaixo nos dois blocos `server`, depois de `server_name`, e rode `sudo nginx -t && sudo systemctl reload nginx`. Elas deixam os links de nova senha e de convite fora do registro de acessos.
   ```nginx
   set $registrar 1;
   if ($uri ~* /(redefinir-senha|convite)/) { set $registrar 0; }
   access_log /var/log/nginx/access.log combined if=$registrar;
   ```

O roteiro não apaga empresas. Para voltar a uma versão anterior depois que a nova já foi usada:

1. `sudo reeflua fechar acme`
2. `sudo reeflua comando acme copiar_dados`, para ter os dados de agora.
3. Os comandos que as voltas abaixo pedem para aquela versão, cada um com `sudo reeflua comando acme` no lugar de `python manage.py`. Por exemplo: `sudo reeflua comando acme migrate intra 0053`.
4. `sudo reeflua atualizar acme <versão anterior>`. Fechada, a empresa continua fechada. O roteiro recusa se faltar um comando do passo 3, e recusa versões anteriores a ele mesmo.
5. Confira com `sudo reeflua abrir acme --so-para <IP>` e, no fim, `sudo reeflua abrir acme`.

#### Atualizar um sistema em uso para a versão com dados cifrados

1. Faça uma cópia do banco e confira se ela abre. As cópias antigas continuam com os dados em texto aberto.
2. Crie `DADOS_CHAVE` e guarde uma cópia fora do servidor.
3. Publique num horário sem uso. A versão anterior não entende o que foi cifrado: mostraria o texto cifrado nas telas e nos PDFs.
4. Publicada a versão nova, tire o sistema do ar e rode `python manage.py trocar_chave`: ele cifra os comprovantes e documentos que já existiam e o que a versão anterior tiver gravado durante a troca.
5. Para voltar atrás, troque antes, nas telas e com o sistema ainda no ar, as chaves da Carteira Digital com mais de 30 letras, que não cabem na versão sem cifra. O comando abaixo mostra os números dos cadastros e dos pedidos que têm uma. Se um desses pedidos já não pode ser modificado, não dá para voltar a essa versão.
   ```bash
   python manage.py shell -c "from intra.models import PerfilSolicitante as P, SolicitacaoReembolso as S; print([p.pk for p in P.objects.all() if len(p.conta_numero) > 30], [s.pk for s in S.objects.all() if len(s.transf_conta_numero or '') > 30])"
   ```
   Depois, ninguém pode usar o sistema do primeiro ao último destes passos:
   1. Tire o sistema do ar. No Render, em plano pago, ligue *Settings > Maintenance Mode*: o site para de responder e o acesso por SSH continua. Espere um minuto, para terminar o que já estava em andamento. Rode de novo o comando acima: se aparecer algum número, abra o sistema e troque a chave antes de continuar.
   2. Rode `python manage.py migrate intra 0034`, ainda com a versão nova e a mesma chave, e depois `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes. O primeiro apaga também o registro de quem consultou dados pessoais e o que apagam as voltas ao `0036`, ao `0037`, ao `0048` e ao `0049`, abaixo.
   3. Publique a versão anterior.
   4. Só então volte a abrir o sistema. Depois do passo 2, a versão nova também dá erro ao salvar.

   Se o passo 2 parar com `value too long`, alguém salvou um pedido durante o comando, e repetir não resolve. Com o sistema fora do ar, rode `python manage.py migrate intra 0036` e depois, de novo, `python manage.py migrate intra 0034`.

Para voltar só à versão anterior ao registro de trocas de senha e e-mail, tire o sistema do ar e rode antes `python manage.py migrate intra 0036`: isso apaga esse registro e tudo o que apagam as voltas ao `0037`, ao `0048` e ao `0049`, abaixo. Sem esse passo, a versão anterior dá erro ao apagar a conta de quem está nele. Rode em seguida `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes.

Para voltar à versão em que o pedido devolvido pelo financeiro sempre passa de novo pelo gestor, tire o sistema do ar e rode antes `python manage.py migrate intra 0037`. Não volte só o código: ao publicar de novo a versão atual, uma aprovação guardada poderia valer para outro valor. O comando apaga essas aprovações, o registro de pedidos excluídos, as datas dos avisos e lembretes e também a contagem e as regras por empresa, como nas voltas abaixo. Rode em seguida `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes.

Para voltar só à versão anterior à contagem de pessoas por mês, tire o sistema do ar e rode antes `python manage.py migrate intra 0049`: isso apaga a contagem. Sem o comando, a versão anterior dá erro ao apagar a conta de quem já enviou pedido. Com ele e a versão atual ainda no ar, enviar pedido, baixar os dados e excluir conta dão erro. Rode em seguida `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes. Ao publicar de novo a versão atual, a contagem é refeita só com os pedidos que ainda existem.

Pedido enviado pela versão antiga durante a publicação da contagem não entra nela. Antes de usar os números para cobrar, rode `python manage.py completar_contagem`: ele mostra o que falta, e `--confirmar` acrescenta, sem apagar nada. Rode logo depois da publicação: reenvios e exclusões de conta feitos depois podem esconder quem ficou de fora. Nesse caso, ele conta a menos.

Para voltar à versão anterior às regras por empresa, tire o sistema do ar e rode antes `python manage.py migrate intra 0048`. O comando apaga a contagem, o registro das trocas de regras, a cidade, a exigência de duas pessoas, o valor do km da empresa e o de cada pedido. Limite por pedido, nome, logo, cor e a regra do próprio pedido continuam. Rode em seguida `python manage.py decifrar_arquivos`: sem ele, a versão anterior não abre os comprovantes. Ao publicar de novo a versão atual, a cidade volta a São Paulo, a exigência de duas pessoas volta desligada e todos os pedidos voltam com R$ 1,10: anote antes as regras e confira os pedidos feitos com outro valor.

Depois de publicar a versão que cifra os comprovantes e documentos, atualize junto o servidor que roda `copiar_dados`, faça uma cópia de segurança, tire o sistema do ar e rode `python manage.py trocar_chave`: sem ele, os que já existiam continuam abertos no disco ou no S3. Se o bucket guarda versões antigas dos arquivos, elas continuam abertas: apague-as. Para voltar a uma versão anterior a essa, por qualquer uma das voltas deste manual, tire antes o sistema do ar e rode, com a versão nova, `python manage.py decifrar_arquivos`. Sem o comando, a versão anterior não abre os comprovantes nem os documentos assinados.

#### Trazer os dados de um sistema anterior

Antes de abrir o sistema às pessoas, entre com a conta do financeiro, abra **Gestores** e confira a lista. Quem estiver nela aprova pedidos: remova quem não deve aprovar. A lista não se corrige sozinha.

### Manual e política em PDF

Os PDFs da tela inicial saem de `intra/templates/intra/manual.html` e de `docs/modelos/politica-de-reembolso.html`. Depois de mudar um deles, rode `python docs/gerar_pdfs.py`. A política é um modelo com valores de exemplo. Com `PERSONALIZACAO_ATIVA`, ele não aparece: o financeiro envia o PDF da empresa em Configurações, e todos passam a ver o novo na hora. Fica guardada só a última versão, no banco, e entra na cópia de segurança. Cada troca fica registrada.

Para voltar à versão anterior à política pela tela, baixe o PDF, tire o sistema do ar e rode antes `python manage.py migrate intra 0052` e `python manage.py decifrar_arquivos`. O primeiro apaga a política enviada; o segundo é o que deixa a versão anterior abrir os comprovantes. Sem o primeiro, as cópias de segurança feitas pela versão anterior não se restauram. As voltas a versões mais antigas apagam a política também.

A versão anterior aos convites funciona com o banco como está. Mesmo assim, para voltar a ela, tire o sistema do ar e rode antes `python manage.py migrate intra 0053`: sem ele, as cópias de segurança feitas pela versão anterior não se restauram. O comando apaga a fila e a situação dos convites. Os links já enviados param de abrir, e quem não criou a senha usa "Primeiro acesso ou esqueceu a senha?", na entrada.

## Resultado

A plataforma transforma o processo de reembolso em um fluxo digital centralizado, com maior organização, rastreabilidade e controle das etapas de solicitação, aprovação, assinatura e pagamento.

---

**Projeto desenvolvido por Leonardo Borda**
Python • Django • PostgreSQL • APIs • Integrações • Desenvolvimento Web
