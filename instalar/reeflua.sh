#!/usr/bin/env bash
# Instala e atualiza as empresas num servidor Ubuntu 24.04. Rode como root. O passo a passo está no README.
#
#   reeflua preparar                                    uma vez por servidor
#   reeflua nova <empresa> <endereço> <e-mail>          instala uma empresa do zero
#   reeflua atualizar <empresa> [versão]                atualiza só esta empresa; se falhar, volta sozinho
#   reeflua restaurar <empresa> <cópia> [--confirmar]   troca os dados desta empresa pelos de uma cópia de segurança
#   reeflua fechar <empresa>                            para o sistema e as tarefas do dia, até você abrir
#   reeflua abrir <empresa> [--so-para <IP>]            volta a abrir, ou abre só para quem está arrumando
#   reeflua comando <empresa> <comando do manage.py>    roda um comando com as variáveis dela
#   reeflua listar                                      empresas, versões e situação
#
# Cada empresa tem usuário do Linux, banco, chaves, arquivos e cópias só dela. O código de cada versão fica uma vez no
# servidor, e cada empresa aponta para a sua. Repetir `preparar` ou uma `nova` que parou no meio continua de onde parou.
set -Eeuo pipefail
umask 022

ORIGEM="${ORIGEM:-https://github.com/bordaleo/reeflua}"
UV_VERSAO="0.14.0"
RAIZ=/srv/reeflua
CONF=/etc/reeflua
export UV_PYTHON_INSTALL_DIR="$RAIZ/python" UV_CACHE_DIR="$RAIZ/cache" UV_NO_PROGRESS=1

dizer() { echo "==> $*" || true; }  # a tela pode ter sumido
morrer() { echo "ERRO: $*" >&2; exit 1; }
como_postgres() { (cd / && runuser -u postgres -- "$@"); }

usar() {  # as variáveis de uma empresa
  empresa="$1"
  [[ "$empresa" =~ ^[a-z][a-z0-9-]{1,20}$ ]] || morrer "o nome curto da empresa usa letras minúsculas, números e hífen, até 21."
  conta="rf-$empresa" casa="$RAIZ/empresas/$empresa" variaveis="$CONF/$empresa.env"
}

instalada() {
  usar "$1"
  [ -e "$casa/instalada" ] || morrer "a empresa $empresa não está instalada. Veja: reeflua listar"
}

variavel() { sed -n "s/^$1=//p" "$variaveis"; }

endereco_dela() { variavel DJANGO_ALLOWED_HOSTS | cut -d, -f1 | tr -d " '\""; }  # pode haver mais de um, com vírgula

# --- Servidor ---

preparar() {
  # shellcheck source=/dev/null
  . /etc/os-release
  [ "${ID:-}-${VERSION_ID:-}" = "ubuntu-24.04" ] || morrer "este roteiro é para o Ubuntu 24.04. Aqui é ${PRETTY_NAME:-outro sistema}."
  dizer "Programas do servidor"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -yq git curl openssl python3-venv postgresql nginx certbot
  systemctl enable --now postgresql nginx
  install -d -m 755 "$RAIZ" "$RAIZ/versoes" "$RAIZ/empresas" /var/www/reeflua
  install -d -m 700 "$CONF" "$CONF/certificados"
  [ -x "$RAIZ/uv/bin/uv" ] || python3 -m venv "$RAIZ/uv"
  "$RAIZ/uv/bin/pip" install -q "uv==$UV_VERSAO"
  [ -d "$RAIZ/codigo.git" ] || git clone -q --bare "$ORIGEM" "$RAIZ/codigo.git"
  servicos
  echo "server_names_hash_bucket_size 128;" >/etc/nginx/conf.d/reeflua.conf  # endereço comprido não cabe no de fábrica
  # Quem já a ligou à mão no nginx.conf não pode ter as duas: o nginx recusaria tudo até este arquivo sair.
  nginx -tq || rm -f /etc/nginx/conf.d/reeflua.conf
  recarregar_nginx
  [ "$(readlink -f "$0")" = /usr/local/sbin/reeflua ] || install -m 755 "$0" /usr/local/sbin/reeflua
  # O certbot renova sozinho. O nginx precisa passar a mostrar o certificado novo.
  install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
  cat >/etc/letsencrypt/renewal-hooks/deploy/reeflua <<'FIM'
#!/bin/sh
# Escrito por `reeflua preparar`. O certbot chama uma vez para cada certificado renovado, com a pasta em RENEWED_LINEAGE.
# O reload só dá o recado: aqui se confere se o nginx passou a mostrar o certificado novo. Nunca liga nem para o nginx
# com uma configuração recusada, porque ele atende todas as empresas.
set -u
dizer() { echo "reeflua: $*" >&2; logger -t reeflua-certificado -- "$*" 2>/dev/null || true; }
falhar() { dizer "ERRO: $*"; exit 1; }
marca() { openssl x509 -noout -fingerprint -sha256 2>/dev/null; }
servido() { timeout 3 openssl s_client -connect 127.0.0.1:443 -servername "$1" </dev/null 2>/dev/null | marca; }

pasta="${RENEWED_LINEAGE:-}"
[ -n "$pasta" ] || falhar "sem RENEWED_LINEAGE: quem chama este arquivo é o certbot."
novo="$(marca <"$pasta/fullchain.pem")" || falhar "não li o certificado novo em $pasta."

# Os endereços das empresas que usam este certificado. Nenhum: o certificado é de outro site deste servidor.
enderecos="$(for site in /etc/nginx/sites-enabled/reeflua-*; do
  [ -e "$site" ] && awk -v c="ssl_certificate $pasta/fullchain.pem;" '$1 == "server_name" { n = $0 } index($0, c) { print n }' "$site"
done | sed 's/^ *server_name //; s/;.*//' | tr ' ' '\n' | sort -u)"

adotou() {  # o nginx troca os processos aos poucos: espera até 10 segundos por endereço
  for endereco in $enderecos; do
    vezes=0
    until [ "$(servido "$endereco")" = "$novo" ]; do
      vezes=$((vezes + 1))
      [ "$vezes" -lt 10 ] || return 1
      sleep 1
    done
  done
}

if ! systemctl is-active -q nginx; then
  dizer "o nginx está parado. O certificado novo de $pasta vale quando ele ligar."
  exit 0
fi
nginx -tq || falhar "o nginx recusa a configuração deste servidor, e o certificado novo de $pasta NÃO está em uso. Nada foi reiniciado. Corrija o que 'nginx -t' mostra e rode: systemctl reload nginx"
for _ in 1 2 3; do
  if systemctl reload nginx && adotou; then exit 0; fi
done
# Reiniciar com a porta presa por outro programa derrubaria todas as empresas, e o certificado antigo ainda vale semanas.
if ss -Hltnp '( sport = :80 or sport = :443 )' | grep -v '"nginx"' >&2; then
  falhar "outro programa usa a porta 80 ou 443, e o certificado novo de $pasta NÃO está em uso. O nginx não foi reiniciado. Veja: ss -ltnp"
fi
dizer "o nginx não passou a usar o certificado novo de $pasta. Reiniciando o nginx: as empresas param por um instante"
systemctl restart nginx || systemctl start nginx || falhar "o nginx NÃO LIGA, e nenhuma empresa deste servidor abre. Veja: systemctl status nginx"
adotou || falhar "nem reiniciado o nginx mostra o certificado novo de $pasta em $endereco. Veja: journalctl -u nginx"
FIM
  chmod 755 /etc/letsencrypt/renewal-hooks/deploy/reeflua
  dizer "Servidor pronto. Agora: reeflua nova <empresa> <endereço> <e-mail do administrador>"
}

servicos() {
  local comum="User=rf-%i
Group=rf-%i
EnvironmentFile=$CONF/%i.env
WorkingDirectory=$RAIZ/empresas/%i/atual/codigo
UMask=0007
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectHome=yes
ProtectSystem=strict"
  cat >/etc/systemd/system/reeflua@.service <<FIM
[Unit]
Description=Reeflua, empresa %i
After=network.target postgresql.service

[Service]
$comum
ReadWritePaths=$RAIZ/empresas/%i/arquivos
RuntimeDirectory=reeflua-%i
RuntimeDirectoryMode=0750
ExecStart=$RAIZ/empresas/%i/atual/venv/bin/gunicorn base.wsgi --bind unix:/run/reeflua-%i/web.sock --workers 2 --timeout 60 --no-control-socket
Restart=always
RestartSec=3
# Uma empresa com problema não ocupa a memória das outras.
MemoryMax=800M

[Install]
WantedBy=multi-user.target
FIM
  cat >/etc/systemd/system/reeflua-tarefas@.service <<FIM
[Unit]
Description=Tarefas do dia da Reeflua, empresa %i
ConditionPathExists=!$RAIZ/empresas/%i/fechada
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=oneshot
$comum
ReadWritePaths=$RAIZ/empresas/%i/arquivos $RAIZ/empresas/%i/copias
ExecStart=$RAIZ/empresas/%i/atual/venv/bin/python manage.py tarefas_do_dia
TimeoutStartSec=3h
FIM
  cat >/etc/systemd/system/reeflua-tarefas@.timer <<FIM
[Unit]
Description=Tarefas do dia da Reeflua, empresa %i

[Timer]
OnCalendar=*-*-* 05:00:00 America/Sao_Paulo
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
FIM
  systemctl daemon-reload
}

# --- Versões do código ---

baixar_versao() {  # põe em $versao a pasta pronta para usar
  local pedida="$1" sha python
  git -C "$RAIZ/codigo.git" fetch -q --prune --tags "$ORIGEM" '+refs/heads/*:refs/heads/*'
  sha="$(git -C "$RAIZ/codigo.git" rev-parse --verify -q "$pedida^{commit}")" || morrer "não achei a versão $pedida."
  git -C "$RAIZ/codigo.git" cat-file -e "$sha:instalar/reeflua.sh" 2>/dev/null || morrer \
    "a versão $pedida é anterior a este roteiro, e não funciona num servidor montado por ele. Nada mudou."
  versao="$RAIZ/versoes/$sha"
  [ -e "$versao/pronta" ] && return
  dizer "Preparando a versão ${sha:0:12}"
  rm -rf "$versao"  # sobra de uma preparação que parou no meio
  install -d -m 755 "$versao/codigo"
  git -C "$RAIZ/codigo.git" archive "$sha" | tar -x -C "$versao/codigo"
  python="$(cat "$versao/codigo/.python-version")"
  "$RAIZ/uv/bin/uv" python install -q "$python"
  "$RAIZ/uv/bin/uv" venv -q --python "$python" "$versao/venv"
  "$RAIZ/uv/bin/uv" pip install -q --python "$versao/venv/bin/python" --no-deps --compile-bytecode -r "$versao/codigo/requirements.txt"
  "$RAIZ/uv/bin/uv" pip check -q --python "$versao/venv/bin/python"
  (cd "$versao/codigo" && env -i PATH=/usr/bin DJANGO_DEBUG=True "$versao/venv/bin/python" manage.py collectstatic --no-input >/dev/null)
  "$versao/venv/bin/python" -m compileall -q "$versao/codigo"
  touch "$versao/pronta"
}

django() {  # roda o manage.py da pasta $1 como a empresa, com as mesmas variáveis do serviço
  local pasta="$1" tela=--pipe outro=()
  shift
  if [ -n "${BANCO:-}" ]; then  # o último arquivo vale por cima
    echo "DATABASE_URL=postgresql:///$BANCO?host=/var/run/postgresql" >"$CONF/_outro_banco.env" || return 1
    outro=(-p EnvironmentFile="$CONF/_outro_banco.env")
  fi
  [ -t 0 ] && [ -t 1 ] && tela=--pty
  systemd-run --quiet --collect --wait "$tela" -p User="$conta" -p Group="$conta" -p EnvironmentFile="$variaveis" \
    "${outro[@]}" -p WorkingDirectory="$pasta/codigo" -p UMask=0077 -p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=strict \
    -p ReadWritePaths="$casa/arquivos $casa/copias $casa/saida" "$pasta/venv/bin/python" manage.py "$@"
}

responde() {
  local endereco
  endereco="$(endereco_dela)"
  for _ in $(seq 30); do
    curl -fsS -o /dev/null --max-time 10 --unix-socket "/run/reeflua-$empresa/web.sock" -H "Host: $endereco" \
      -H "X-Forwarded-Proto: https" http://localhost/login/ 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

# --- Empresa nova ---

nova() {
  [ $# -ge 3 ] || morrer "use: reeflua nova <empresa> <endereço> <e-mail do administrador>"
  local endereco="$2" email="$3" de_teste="${4:-}"
  usar "$1"
  [ -d "$RAIZ/codigo.git" ] || morrer "rode antes: reeflua preparar"
  [[ "$endereco" =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$ ]] || morrer "o endereço vai sem https:// e em minúsculas: reembolsos.empresa.com.br"
  [[ "$email" =~ ^[^[:space:]@,\;\<\>]+@[^[:space:]@,\;\<\>]+\.[^[:space:]@,\;\<\>]+$ ]] || morrer "o e-mail do administrador não parece certo."
  [ -z "$de_teste" ] || [ "$de_teste" = --certificado-de-teste ] || morrer "não conheço a opção $de_teste."
  [ ! -e "$casa/instalada" ] || morrer "a empresa $empresa já está instalada. Para atualizar: reeflua atualizar $empresa"
  if [ -e "$variaveis" ]; then
    local duas="as duas linhas em $variaveis: DJANGO_ALLOWED_HOSTS e DJANGO_CSRF_TRUSTED_ORIGINS"
    [ "$(endereco_dela)" = "$endereco" ] || morrer \
      "a instalação de $empresa começou com o endereço $(endereco_dela). Use o mesmo, ou corrija $duas."
    # É dela que saem os links dos e-mails das tarefas do dia.
    [[ ",$(variavel DJANGO_CSRF_TRUSTED_ORIGINS | tr -d " '\"")," = *",https://$endereco,"* ]] || morrer \
      "falta https://$endereco em DJANGO_CSRF_TRUSTED_ORIGINS. Corrija $duas."
  fi
  endereco_livre "$endereco"
  baixar_versao "${VERSAO:-main}"

  dizer "Usuário, pastas e chaves"
  id "$conta" >/dev/null 2>&1 || useradd --system --user-group --home-dir "$casa" --no-create-home --shell /usr/sbin/nologin "$conta"
  install -d -m 755 "$casa"
  install -d -m 700 -o "$conta" -g "$conta" "$casa/arquivos" "$casa/copias" "$casa/saida"
  install -d -m 700 "$casa/antes"
  # Nunca por cima: outra chave deixaria os dados desta empresa sem abrir.
  [ -e "$variaveis" ] || escrever_variaveis "$endereco"

  dizer "Banco"
  [ -n "$(como_postgres psql -XAtc "SELECT 1 FROM pg_roles WHERE rolname = '$conta'")" ] || como_postgres createuser "$conta"
  local bancos administradores
  bancos="$(quantos_bancos "$conta")" || morrer "o PostgreSQL não respondeu. Rode de novo o mesmo comando."
  [ "$bancos" != 0 ] || criar_banco "$conta"
  fechar_banco "$conta"
  django "$versao" migrate --no-input
  administradores="$(contar_administradores)" || morrer "o PostgreSQL não respondeu. Rode de novo o mesmo comando."
  if [ "$administradores" = 0 ]; then
    django "$versao" createsuperuser --no-input --username administrador --email "$email"
  fi

  dizer "Serviço"
  ln -sfn "$versao" "$casa/atual"
  systemctl enable -q "reeflua@$empresa" "reeflua-tarefas@$empresa.timer"
  systemctl restart "reeflua@$empresa"
  responde || morrer "o sistema não respondeu. Veja: journalctl -u reeflua@$empresa"
  systemctl start "reeflua-tarefas@$empresa.timer"

  dizer "Endereço"
  usermod -aG "$conta" www-data  # para o nginx alcançar o serviço, e só ele
  certificado "$endereco" "$email" "$de_teste"
  touch "$casa/instalada"
  cat <<FIM

$empresa está no ar em https://$endereco

Falta você:
1. Guardar DADOS_CHAVE e COPIA_CHAVE fora deste servidor. Sem elas, os dados não voltam. Estão em $variaveis
2. Criar a senha do administrador: reeflua comando $empresa changepassword administrador
3. Dar o papel do financeiro, senão ninguém autoriza gestor, aprova nem paga: entrar em https://$endereco/admin/ com
   essa conta, abrir Usuários, administrador, e em "Regras de usuários" acrescentar Gestor Administrativo e salvar.
   Para outra pessoa, o mesmo caminho na conta dela
4. Preencher o e-mail (EMAIL_*, DEFAULT_FROM_EMAIL e AVISO_DE_ERRO_EMAIL) em $variaveis e rodar: systemctl restart reeflua@$empresa
5. Mandar as cópias para fora deste servidor, senão elas somem junto com ele: COPIA_DESTINO=s3://bucket/pasta, com
   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY e AWS_S3_REGION_NAME (a região desse bucket), ou outro disco montado em
   $casa/copias, com dono $conta. Prove com: systemctl start reeflua-tarefas@$empresa
6. Apontar um vigia para https://$endereco/saude/
FIM
}

endereco_livre() {  # com o mesmo endereço em duas, o nginx mandaria as pessoas de uma para a outra
  local outra dela
  for outra in "$CONF"/*.env; do
    [ -e "$outra" ] && [ "$outra" != "$variaveis" ] || continue
    dela="$(sed -n 's/^DJANGO_ALLOWED_HOSTS=//p' "$outra" | tr -d " '\"")"
    [[ ",$dela," != *",$1,"* ]] || morrer "o endereço $1 já é da empresa $(basename "$outra" .env). Nada mudou."
  done
}

escrever_variaveis() {
  local chave="import secrets; print(secrets.token_urlsafe(48))" novo="$variaveis.novo"
  (
    umask 077
    cat >"$novo" <<FIM
# Variáveis de $empresa. O que cada uma faz está em .env.example. Depois de mudar: systemctl restart reeflua@$empresa
# Valor com várias linhas (a chave do DocuSign), espaço ou barra invertida vai entre aspas simples: VARIAVEL='valor'
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=$(python3 -c "$chave")
DJANGO_ALLOWED_HOSTS=$1
DJANGO_CSRF_TRUSTED_ORIGINS=https://$1
ATRAS_DE_PROXY=True
DATABASE_URL=postgresql:///$conta?host=/var/run/postgresql
ARQUIVOS_PASTA=$casa/arquivos
# Guarde estas duas fora do servidor, longe das cópias.
DADOS_CHAVE=$(python3 -c "$chave")
COPIA_CHAVE=$(python3 -c "$chave")
COPIA_DESTINO=$casa/copias
COPIA_DIAS=30
# Só para COPIA_DESTINO=s3://... A região é a desse bucket.
# Não acrescente AWS_STORAGE_BUCKET_NAME: ela muda o lugar dos comprovantes, e os que já estão aqui não abririam.
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_S3_REGION_NAME=us-east-2
PERSONALIZACAO_ATIVA=False
EMAIL_HOST=
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL=
AVISO_DE_ERRO_EMAIL=
PRIVACIDADE_CONTATO=
FIM
  )
  mv "$novo" "$variaveis"  # inteiro ou nada
}

# 0 ou 1. Se a pergunta falhar, a função falha: não saber não é o mesmo que não existir.
quantos_bancos() { como_postgres psql -XAtc "SELECT count(*) FROM pg_database WHERE datname = '$1'"; }

criar_banco() { como_postgres createdb -O "$conta" -T template0 -E UTF8 "$1"; }

fechar_banco() { como_postgres psql -Xqc "REVOKE ALL ON DATABASE \"$1\" FROM PUBLIC"; }

contar_administradores() { como_postgres psql -XAt -d "$conta" -c "SELECT count(*) FROM auth_user WHERE is_superuser"; }

certificado() {
  local endereco="$1" email="$2" pasta="/etc/letsencrypt/live/$1" site="/etc/nginx/sites-available/reeflua-$empresa"
  # O link de nova senha e o de convite valem por dias: ficam fora do registro de acessos, como no do sistema.
  local registro="set \$registrar 1;
    if (\$uri ~* /(redefinir-senha|convite)/) { set \$registrar 0; }
    access_log /var/log/nginx/access.log combined if=\$registrar;"
  local desafio="server {
    listen 80;
    listen [::]:80;
    server_name $endereco;
    $registro
    location /.well-known/acme-challenge/ { root /var/www/reeflua; }
    location / { return 301 https://\$host\$request_uri; }
}"
  if [ -n "$3" ]; then
    pasta="$CONF/certificados/$empresa"
    install -d -m 700 "$pasta"
    openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=reeflua" -addext "subjectAltName=DNS:$endereco" \
      -keyout "$pasta/privkey.pem" -out "$pasta/fullchain.pem" 2>/dev/null
  elif [ ! -e "$pasta/fullchain.pem" ]; then
    por_no_nginx "$desafio" 301 "http://$endereco/"
    certbot certonly --non-interactive --agree-tos --webroot -w /var/www/reeflua -d "$endereco" -m "$email" || morrer \
      "o certificado não saiu. O endereço $endereco já aponta para este servidor, com as portas 80 e 443 abertas? Depois, rode de novo o mesmo comando."
  fi
  por_no_nginx "$desafio
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $endereco;
    ssl_certificate $pasta/fullchain.pem;
    ssl_certificate_key $pasta/privkey.pem;
    client_max_body_size 250m;
    $registro
    # reeflua fechar e abrir. Também fica fechada enquanto uma versão nova é provada.
    set \$fechada '';
    if (-f $casa/fechada) { set \$fechada sim; }
    if (-f $casa/so-para/\$remote_addr) { set \$fechada ''; }
    if (\$fechada) { return 503; }
    location / {
        proxy_pass http://unix:/run/reeflua-$empresa/web.sock;
        proxy_set_header Host \$host;
        # Escritos aqui, por cima do que o navegador mandar: entram no registro das assinaturas.
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 70s;
    }
}" "$(if [ -e "$casa/fechada" ]; then echo 503; else echo 200; fi)" "https://$endereco/login/"
}

# Põe a configuração $1 e só segue se a página $3 responder $2.
# A recusada sai: ligada, o nginx não renovaria certificado nem subiria de novo, para todas as empresas.
por_no_nginx() {
  local ligado="/etc/nginx/sites-enabled/reeflua-$empresa" antes='' ficou="ela foi retirada"
  [ ! -e "$site" ] || antes="$(cat "$site")"
  echo "$1" >"$site"
  ln -sfn "$site" "$ligado"
  if ! nginx -tq; then
    config_de_antes
    morrer "o nginx recusou a configuração de $empresa, e $ficou. Nada mudou para as outras empresas."
  fi
  # O reload só dá o recado: diz que deu certo mesmo se o nginx continuar com a configuração de antes.
  ! systemctl reload nginx || ! pagina_responde "$2" "$3" || return 0
  dizer "O nginx não passou a usar a configuração de $empresa. Reiniciando o nginx: as outras empresas param por um instante"
  ! systemctl restart nginx || ! pagina_responde "$2" "$3" || return 0
  { journalctl -u nginx -n 10 --no-pager; tail -n 10 /var/log/nginx/error.log; } >&2 || true
  config_de_antes
  systemctl restart nginx || morrer "o nginx não liga, e nenhuma empresa deste servidor abre. O motivo está acima. Veja: systemctl status nginx"
  morrer "$3 não respondeu pelo nginx, e a configuração de $empresa não ficou: $ficou. O motivo pode estar acima, ou outro programa usa a porta: ss -ltnp"
}

config_de_antes() {
  if [ -n "$antes" ]; then echo "$antes" >"$site"; ficou="a anterior voltou"; else rm -f -- "$ligado" "$site"; fi
  nginx -tq 2>/dev/null || rm -f -- "$ligado"
}

pagina_responde() {  # neste servidor, pelo nginx, como quem visita
  local endereco="${2#*://}"
  endereco="${endereco%%/*}"
  for _ in $(seq 10); do
    [ "$(curl -ks --noproxy '*' -o /dev/null --max-time 10 -w '%{http_code}' --resolve "$endereco:80:127.0.0.1" \
      --resolve "$endereco:443:127.0.0.1" "$2")" != "$1" ] || return 0
    sleep 1
  done
  return 1
}

recarregar_nginx() {
  nginx -tq || morrer "o nginx recusou a configuração do servidor. O motivo está acima."
  systemctl reload nginx
}

# --- Atualizar e restaurar ---

a_salvo() {  # o servidor faz o trabalho: se a conexão de quem mandou cair, ele termina do mesmo jeito
  instalada "$2"
  local registro="/var/log/reeflua/$empresa.log" saida=0
  install -d -m 700 /var/log/reeflua
  echo "--- $(date '+%d/%m/%Y %H:%M:%S') reeflua $*" >>"$registro"
  tail --pid=$$ -n "+$(($(wc -l <"$registro") + 1))" -f "$registro" &
  systemd-run --quiet --collect --wait --unit "reeflua-trabalho-$empresa" -E REEFLUA_A_SALVO=1 -E ORIGEM="$ORIGEM" -E VERSAO="${VERSAO:-}" -E HOME=/root \
    -E LANG=C.UTF-8 -p StandardOutput="append:$registro" -p StandardError="append:$registro" /usr/local/sbin/reeflua "$@" </dev/null || saida=$?
  sleep 1.5  # o tail ainda está mostrando o fim
  exit "$saida"
}

atualizar() {
  [ $# -ge 1 ] && [ $# -le 2 ] || morrer "use: reeflua atualizar <empresa> [versão]. Uma empresa por vez."
  instalada "$1"
  local antiga copia estava_fechada=
  [ ! -e "$casa/fechada" ] || estava_fechada=sim  # e continua: é assim que se volta a uma versão anterior
  antiga="$(readlink -f "$casa/atual")"
  baixar_versao "${2:-main}"
  [ "$versao" != "$antiga" ] || { dizer "$empresa já está nesta versão."; return; }
  so_para_frente "$conta"
  # Com a nova ainda parada: variável que falta ou programa que não abre aparece antes de tirar a empresa do ar.
  django "$versao" check || morrer "a versão nova não liga com as variáveis de $empresa. Nada mudou."
  cabe

  tirar_do_ar
  guardar_banco
  if django "$versao" migrate --no-input && ligar "$versao"; then
    reabrir
    dizer "$empresa está na versão ${versao##*/}"
    limpar_sobras
    if [ $# = 1 ] && ! cmp -s "$versao/codigo/instalar/reeflua.sh" /usr/local/sbin/reeflua; then
      dizer "Este roteiro também mudou. Para trocar o do servidor: sudo bash $versao/codigo/instalar/reeflua.sh preparar"
    fi
    return
  fi
  voltar
}

restaurar() {  # monta tudo num banco ao lado, com a empresa no ar: se a cópia não servir, nada muda para ela
  [ $# -ge 2 ] && [ -n "$2" ] && [ "${2#-}" = "$2" ] || morrer \
    "use: reeflua restaurar <empresa> <cópia> [--confirmar]. As cópias: reeflua comando <empresa> restaurar_dados"
  instalada "$1"
  local antiga copia estava_fechada='' de="$2" volta="${conta}_volta" BANCO='' montou=0
  local postos=''  # o que dizer se parar depois de os comprovantes da cópia irem para a pasta da empresa
  shift 2
  [ ! -e "$casa/fechada" ] || estava_fechada=sim
  antiga="$(readlink -f "$casa/atual")"
  versao="$antiga"
  [ -z "${VERSAO:-}" ] || baixar_versao "$VERSAO"  # a do dia da cópia
  if [[ " $* " != *" --confirmar "* ]]; then
    if [ "${de%.dump}" != "$de" ]; then
      como_postgres pg_restore -l <"$de" >/dev/null || morrer "essa cópia não abre."
      data_da_copia
    else
      django "$versao" restaurar_dados "$de" "$@" || morrer "essa cópia não pode ser usada."
    fi
    dizer "Só conferi. Para trocar os dados de $empresa pelos da cópia, repita com --confirmar."
    return
  fi
  como_postgres dropdb --force --if-exists "$volta" || true  # sobra de uma tentativa que parou no meio, que ocupa espaço
  cabe "$(tamanho_da_copia "$@")"
  # Antes de montar: recusar só na hora de tirar do ar deixaria os comprovantes da cópia já na pasta.
  ! tarefas_rodando || morrer "as tarefas do dia de $empresa estão rodando. Nada mudou. Espere terminarem."

  [ "${de%.dump}" = "$de" ] || data_da_copia
  dizer "Montando os dados da cópia ao lado"
  trap '' INT TERM HUP
  BANCO="$volta"
  montar "$de" "$@" || montou=$?
  if [ "$montou" != 0 ]; then
    como_postgres dropdb --force --if-exists "$volta" || true
    morrer "a cópia não pôde ser usada. O motivo está acima.${postos:- Nada mudou em $empresa.}"
  fi
  BANCO=''
  tirar_do_ar
  guardar_banco
  if trocar_banco "$volta" && ligar "$antiga"; then
    dizer "$empresa tem os dados da cópia e está FECHADA para as pessoas. O banco que estava aqui ficou em ${copia:-lugar nenhum: ele já não existia}"
    dizer "$(passo_5)"
    return
  fi
  voltar
}

passo_5() { echo "Siga o passo 5 de \"Para restaurar\", no README. Para entrar só você: reeflua abrir $empresa --so-para <seu IP>. No fim: reeflua abrir $empresa"; }

data_da_copia() { dizer "Cópia feita em $(como_postgres pg_restore -l <"$de" | sed -n 's/^; *Archive created at //p')"; }

montar() {  # chamada com ||, que desliga o set -e: cada passo confere o anterior
  local de="$1"
  shift
  como_postgres dropdb --force --if-exists "$volta" && criar_banco "$volta" && fechar_banco "$volta" || return 1
  if [ "${de%.dump}" != "$de" ]; then
    como_postgres pg_restore --exit-on-error -d "$volta" <"$de" || return 1
    (versao="$antiga" && so_para_frente "$volta") || return 1
  else
    django "$versao" migrate --no-input || return 1
    postos=" O banco de $empresa não mudou. Sobre os comprovantes, vale o que a mensagem acima diz."
    django "$versao" restaurar_dados "$de" "$@" || return 1
    postos=" O banco não mudou, mas os comprovantes da cópia já estão na pasta de $empresa. Ao repetir, use também --usar-arquivos-que-ja-estao."
  fi
  django "$antiga" migrate --no-input  # se a cópia é de uma versão anterior
}

so_para_frente() {  # o código antigo não entende um banco que a versão nova já mudou
  local migracao aplicadas
  aplicadas="$(como_postgres psql -XAt -d "$1" -c "SELECT name FROM django_migrations WHERE app = 'intra'")" || morrer "não li o banco $1."
  while read -r migracao; do
    [ -e "$versao/codigo/intra/migrations/$migracao.py" ] || morrer \
      "a versão do código é mais antiga que o banco ($migracao). Nada mudou. O README explica como voltar."
  done <<<"$aplicadas"
}

tarefas_rodando() {
  case "$(systemctl show -P ActiveState "reeflua-tarefas@$empresa.service")" in inactive | failed) return 1 ;; esac
}

tamanho_da_copia() {  # quanto ela ainda pode ocupar depois de aberta. Recebe as opções de `restaurar`
  local arquivo="$de" onde falta
  onde="$(variavel COPIA_DESTINO | tr -d "'\"")"
  [ -f "$arquivo" ] || arquivo="$onde/$de"
  if [ ! -f "$arquivo" ]; then  # noutro lugar, ou não existe: quem monta diz
    echo 0
  elif [ "${de%.dump}" != "$de" ]; then
    echo $(($(stat -Lc %s "$arquivo") * 5))  # a do banco é comprimida
  else
    falta="$(stat -Lc %s "$arquivo")"
    # Os comprovantes que já estão na pasta não são gravados de novo.
    [[ " $* " != *" --usar-arquivos-que-ja-estao "* ]] || falta=$((falta - $(du -sb "$casa/arquivos" | cut -f1)))
    echo $((falta > 0 ? falta : 0))
  fi
}

cabe() {  # a cópia e o segundo banco, com folga: disco cheio pararia todas as empresas. $1: o que mais vai entrar
  local tamanho livre
  tamanho="$(como_postgres psql -XAtc "SELECT coalesce(max(pg_database_size(datname)), 0) FROM pg_database WHERE datname = '$conta'")"
  livre="$(df --output=avail -B1 "$casa" /var/lib/postgresql | tail -n +2 | sort -n | head -n 1)"
  [ "$livre" -gt $((tamanho * 3 + ${1:-0} + 300000000)) ] || morrer "falta espaço em disco no servidor. Nada mudou."
}

tirar_do_ar() {
  dizer "Tirando $empresa do ar"
  trap '' INT TERM HUP  # daqui até o fim, ou termina ou volta
  touch "$casa/fechada"  # vale também se o servidor reiniciar no meio
  systemctl stop "reeflua-tarefas@$empresa.timer" || nao_parou
  if tarefas_rodando; then
    como_postgres dropdb --force --if-exists "${conta}_volta" || true  # o que `restaurar` montou ao lado
    reabrir
    morrer "as tarefas do dia de $empresa estão rodando. Espere terminarem.${postos:- Nada mudou.}"
  fi
  systemctl stop "reeflua@$empresa" || nao_parou
}

nao_parou() {
  como_postgres dropdb --force --if-exists "${conta}_volta" || true  # ocuparia espaço até alguém restaurar de novo
  morrer "o servidor não conseguiu parar $empresa, e ela está FECHADA para as pessoas. Veja: systemctl status reeflua@$empresa. Para abrir: reeflua abrir $empresa.${postos:- Os dados não mudaram.}"
}

reabrir() {  # só se estava aberta: quem fechou de propósito é quem abre
  if [ -n "$estava_fechada" ]; then
    dizer "$empresa continua fechada, como estava. Para abrir: reeflua abrir $empresa"
    return
  fi
  rm -rf "$casa/fechada" "$casa/so-para"
  systemctl start "reeflua-tarefas@$empresa.timer"
}

guardar_banco() {  # põe em $copia o arquivo, que `voltar` usa
  local respondeu=0 bancos
  bancos="$(quantos_bancos "$conta")" || bancos=''
  [ "$bancos" != 0 ] || { copia=''; return 0; }  # uma troca anterior parou no meio
  copia="$casa/antes/$(date +%Y%m%d-%H%M%S).dump"
  # Só ganha o nome quando está inteira: a última da pasta é sempre a de antes da última mudança no banco.
  if [ "$bancos" != 1 ] || ! (umask 077 && como_postgres pg_dump -Fc "$conta" >"$copia.parcial") \
    || ! como_postgres pg_restore -l <"$copia.parcial" >/dev/null || ! sync "$copia.parcial" || ! mv "$copia.parcial" "$copia"; then
    rm -f -- "$copia.parcial"
    como_postgres dropdb --force --if-exists "${conta}_volta" || true  # o que `restaurar` montou ao lado
    ligar "$antiga" || respondeu=$?
    reabrir
    [ "$respondeu" = 0 ] || morrer "a cópia do banco não saiu, e $empresa NÃO respondeu ao religar. Veja: journalctl -u reeflua@$empresa"
    morrer "a cópia do banco não saiu, e $empresa continua como estava.${postos:- Nada mudou.}"
  fi
  dizer "Banco guardado em $copia"
  sync  # se o servidor cair durante a mudança, a cópia e esta linha do registro já estão no disco
}

voltar() {
  local respondeu=0
  dizer "Não deu certo. Voltando ao que era antes"
  systemctl stop "reeflua@$empresa" || true
  apontar "$antiga"
  if [ -z "$copia" ] && [ "$(quantos_bancos "$conta")" = 1 ]; then
    morrer "os dados da cópia estão no lugar, mas $empresa não respondeu e está fechada. Veja: journalctl -u reeflua@$empresa. Resolva isso primeiro. $(passo_5)"
  fi
  [ -n "$copia" ] || morrer "a troca não terminou, e $empresa está fechada e sem banco. Resolva o motivo acima e rode de novo o mesmo comando${postos:+, com --usar-arquivos-que-ja-estao}."
  devolver_banco || morrer \
    "o banco NÃO voltou, e $empresa está fechada. Resolva o motivo acima e rode: reeflua restaurar $empresa $copia --confirmar"
  ligar "$antiga" || respondeu=$?
  [ "$respondeu" = 0 ] || morrer "o banco voltou, mas $empresa não respondeu e está fechada. Veja: journalctl -u reeflua@$empresa. Depois: reeflua abrir $empresa"
  reabrir
  morrer "$empresa voltou à versão e aos dados de antes. O motivo está acima.${postos:-}"
}

apontar() { ln -sfn "$1" "$casa/atual.novo" && mv -T "$casa/atual.novo" "$casa/atual"; }

ligar() { apontar "$1" && systemctl restart "reeflua@$empresa" && responde; }

devolver_banco() {  # o banco com problema só sai depois que a cópia voltou inteira
  local volta="${conta}_volta"  # com sublinhado, que nome de empresa não tem
  como_postgres dropdb --force --if-exists "$volta" \
    && criar_banco "$volta" \
    && como_postgres pg_restore --exit-on-error -d "$volta" <"$copia" \
    && trocar_banco "$volta"
}

trocar_banco() {
  como_postgres dropdb --force --if-exists "$conta" \
    && como_postgres psql -Xqc "ALTER DATABASE \"$1\" RENAME TO \"$conta\"" \
    && fechar_banco "$conta"
}

limpar_sobras() {  # as três últimas cópias ficam, com dados da empresa; dos códigos, os em uso e o que saiu agora
  local pasta em_uso
  find "$casa/antes" -name '*.parcial' -delete
  find "$casa/antes" -name '*.dump' | sort | head -n -3 | xargs -r rm --
  em_uso="$(readlink -f "$RAIZ"/empresas/*/atual) $antiga"
  for pasta in "$RAIZ"/versoes/*; do
    [[ "$em_uso" = *"$pasta"* ]] || rm -rf -- "$pasta"
  done
}

# --- Fechar e abrir para as pessoas ---

fechar() {
  [ $# = 1 ] || morrer "use: reeflua fechar <empresa>"
  instalada "$1"
  local estava_fechada='' postos=''
  [ ! -e "$casa/fechada" ] || estava_fechada=sim
  [ ! -e "$casa/so-para" ] || postos=" O acesso liberado com --so-para foi retirado."
  rm -rf "$casa/so-para"  # senão, quem estava liberado entraria quando o servidor reiniciasse
  tirar_do_ar
  dizer "$empresa está fechada, mesmo se o servidor reiniciar. Para abrir: reeflua abrir $empresa"
}

abrir() {
  [ $# = 1 ] || { [ $# = 3 ] && [ "$2" = --so-para ]; } || morrer "use: reeflua abrir <empresa> [--so-para <IP>]"
  instalada "$1"
  if [ $# = 3 ]; then
    [[ "$3" =~ ^[0-9a-f.:]{7,45}$ ]] || morrer "o IP não parece certo. É o do seu computador na internet."
    touch "$casa/fechada"
    rm -rf "$casa/so-para"  # só para este: quem foi liberado antes sai
    install -d -m 755 "$casa/so-para"
    touch "$casa/so-para/$3"
  fi
  systemctl restart "reeflua@$empresa"
  responde || morrer "$empresa não respondeu$([ ! -e "$casa/fechada" ] || echo ", e está fechada para as pessoas"). Veja: journalctl -u reeflua@$empresa"
  if [ $# = 3 ]; then
    dizer "$empresa abre só para $3, e as tarefas do dia não começam enquanto estiver assim. Para abrir a todos: reeflua abrir $empresa"
    return
  fi
  local estava_fechada=
  reabrir
  dizer "$empresa está aberta"
}

# --- O resto ---

comando() {
  [ $# -ge 2 ] || morrer "use: reeflua comando <empresa> <comando>. Por exemplo: reeflua comando acme changepassword administrador"
  instalada "$1"
  shift
  django "$(readlink -f "$casa/atual")" "$@"
}

listar() {
  local pasta
  for pasta in "$RAIZ"/empresas/*/; do
    [ -d "$pasta" ] || { echo "Nenhuma empresa."; return; }
    usar "$(basename "$pasta")"
    [ -e "$casa/instalada" ] || { echo "$empresa: instalação incompleta. Rode de novo o comando nova."; continue; }
    echo "$empresa: https://$(endereco_dela), versão $(basename "$(readlink -f "$casa/atual")" | cut -c1-12)," \
      "serviço $(systemctl is-active "reeflua@$empresa"), $(situacao), $(certificado_ate)"
  done
}

certificado_ate() {  # o que o nginx mostra a quem visita, e não o do arquivo
  local fim
  fim="$(timeout 5 openssl s_client -connect 127.0.0.1:443 -servername "$(endereco_dela)" </dev/null 2>/dev/null \
    | openssl x509 -noout -enddate 2>/dev/null)" || true
  if [ -n "$fim" ]; then echo "certificado até $(date -d "${fim#*=}" +%d/%m/%Y)"; else echo "o nginx NÃO mostra o certificado"; fi
}

situacao() {  # quem sabe das tarefas do dia, do e-mail e das falhas é a página de saúde
  local saude
  if [ -e "$casa/fechada" ]; then
    echo "FECHADA para as pessoas"
  elif ! systemctl is-active -q "reeflua-tarefas@$empresa.timer"; then
    echo "tarefas do dia DESLIGADAS"
  else
    saude="$(curl -sS --max-time 20 --unix-socket "/run/reeflua-$empresa/web.sock" -H "Host: $(endereco_dela)" \
      -H "X-Forwarded-Proto: https" http://localhost/saude/ 2>/dev/null)" || saude="não respondeu"
    echo "saúde: ${saude:0:40}"
  fi
}

principal() {
  local acao="${1:-}"
  case "$acao" in
    preparar | nova | atualizar | restaurar | fechar | abrir | comando | listar) ;;
    *) sed -n '2,11p' "$0" | cut -c3-; exit 1 ;;
  esac
  [ "$(id -u)" = 0 ] || morrer "rode como root: sudo reeflua $acao"
  if [[ "$acao" = atualizar || "$acao" = restaurar ]] && [ $# -ge 2 ] && [ -z "${REEFLUA_A_SALVO:-}" ]; then
    a_salvo "$@"
  fi
  shift
  if [ "$acao" != listar ] && [ "$acao" != comando ]; then
    exec 9>/run/reeflua.lock
    flock -n 9 || morrer "outro reeflua está trabalhando neste servidor. Espere terminar."
  fi
  "$acao" "$@"
}

principal "$@"
