#!/usr/bin/env bash
# Prova do roteiro numa máquina descartável: instala duas empresas do zero, atualiza uma e faz uma atualização falhar.
# Roda no GitHub (.github/workflows/instalar.yml). Não rode num servidor com empresas: ele cria e estraga coisas.
set -Eeuo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Só numa máquina descartável."; exit 1; }
falhou() {
  trap - ERR
  set +e
  echo "FALHOU na linha $1"
  journalctl -u "reeflua*" --no-pager | tail -n 80
  systemctl status nginx --no-pager
  journalctl -u nginx --no-pager | tail -n 40
  tail -n 40 /var/log/nginx/error.log
  ss -ltnp
  /usr/bin/ss -ltnp
  ls -l /etc/nginx/sites-enabled
  exit 1
}
trap 'falhou "$LINENO"' ERR

export ORIGEM="$PWD"
git config --system --add safe.directory '*'
git config --global user.name teste
git config --global user.email teste@example.test
git checkout -q -B main

recusa() {  # "! comando" não para o roteiro quando o comando dá certo
  if "$@"; then echo "FALHOU: não podia dar certo: $*"; return 1; fi
}
recusa_por() {  # recusar por outro motivo não prova nada
  local motivo="$1"
  shift
  recusa "$@" >/tmp/saida 2>&1 || { cat /tmp/saida; return 1; }
  cat /tmp/saida
  grep -qF "$motivo" /tmp/saida
}
certo() { echo "certo: $*"; }
pagina() { curl -ksS --max-time 20 --resolve "$1.example.test:443:127.0.0.1" -o /tmp/pagina -w '%{http_code}' "https://$1.example.test$2"; }
da_200() {  # o nginx relê a configuração sem esperar
  for _ in $(seq 40); do [ "$(pagina "$1" /login/)" != 200 ] || return 0; sleep 0.5; done
  return 1
}
nascimento() { systemctl show -P InvocationID "reeflua@$1"; }  # muda quando o serviço para ou reinicia
no_banco() { runuser -u postgres -- psql -XAt -d "rf-$1" -c "$2"; }
espera_acabar() {
  for _ in $(seq 120); do
    [ "$(systemctl show -P ActiveState reeflua-trabalho-acme.service)" != inactive ] || return 0
    sleep 2
  done
  return 1
}
como_antes() {  # depois de uma volta: versão, dados, página, tarefas ligadas e banco fechado às outras empresas
  test "$(versao_de acme)" = "$boa"
  test "$(no_banco acme "SELECT first_name FROM auth_user")" = fica
  test "$(pagina acme /login/)" = 200
  systemctl is-active reeflua-tarefas@acme.timer
  recusa runuser -u rf-beta-sul -- psql -XAt -d rf-acme -c 'SELECT 1' 2>/dev/null
}
versao_de() { basename "$(readlink -f "/srv/reeflua/empresas/$1/atual")"; }

# A máquina do GitHub às vezes tem um programa dela na porta 443, e o nginx não ligaria. Aqui ele roda numa rede separada,
# só dele, e quem fala com ele entra nela. O resto fica na rede da máquina, que tem a internet.
rede=/run/netns/teste
echo "Na porta 443 desta máquina:"
ss -ltnp '( sport = :443 )'
ip netns add teste
ip -n teste link set lo up
install -d /etc/systemd/system/nginx.service.d
printf '[Service]\nNetworkNamespacePath=%s\n' "$rede" >/etc/systemd/system/nginx.service.d/teste.conf
systemctl daemon-reload
if systemctl is-active -q nginx; then systemctl restart nginx; fi
na_rede() {  # $1, chamado com $2 entre as opções, roda na rede do nginx
  cat >"/usr/local/bin/$1" <<FIM
#!/bin/sh
case "\$*" in $2) exec nsenter --net=$rede /usr/bin/$1 "\$@" ;; esac
exec /usr/bin/$1 "\$@"
FIM
  chmod 755 "/usr/local/bin/$1"
}
na_rede curl '*:127.0.0.1*'
na_rede openssl 's_client*'
na_rede ss '*'
hash -r

bash instalar/reeflua.sh preparar
reeflua preparar  # repetir não estraga
for empresa in acme beta-sul; do
  reeflua nova "$empresa" "$empresa.example.test" "dono@$empresa.example.test" --certificado-de-teste
  da_200 "$empresa"
  estatico="$(grep -o '/static/[^"]*\.css' /tmp/pagina | head -n 1)"
  test "$(pagina "$empresa" "$estatico")" = 200
  test "$(pagina "$empresa" /saude/)" = 200
done
# O serviço grava comprovantes, e só onde pode.
no_servico() { nsenter -t "$(systemctl show -P MainPID reeflua@acme)" -m runuser -u rf-acme -- "$@"; }
no_servico touch /srv/reeflua/empresas/acme/arquivos/prova
rm /srv/reeflua/empresas/acme/arquivos/prova
recusa no_servico touch /srv/reeflua/empresas/acme/copias/prova 2>/dev/null
recusa sh -c "journalctl -u 'reeflua@*' --no-pager | grep -F '[ERROR]'"
certo "duas empresas no ar, do zero, sem erro no registro"

grep -q '^AWS_S3_REGION_NAME=.' /etc/reeflua/acme.env
for caminho in /convite/x/prova-de-link/ /redefinir-senha/x/prova-de-link/ /%63onvite/x/prova-de-link/ "/login/?prova-de-entrada"; do
  pagina acme "$caminho" >/dev/null
  curl -sS --max-time 20 --resolve acme.example.test:80:127.0.0.1 -o /dev/null "http://acme.example.test$caminho"
done
sleep 1  # o nginx anota depois de responder
test "$(grep -cF "prova-de-entrada" /var/log/nginx/access.log)" = 2
recusa grep -F "prova-de-link" /var/log/nginx/access.log
certo "links de nova senha e de convite ficam fora do registro do nginx"

vence() { date -d "$(openssl x509 -noout -enddate <"/etc/reeflua/certificados/$1/fullchain.pem" | cut -d= -f2)" +%d/%m/%Y; }
reeflua listar | grep -F "acme: " | grep -F "certificado até $(vence acme)"
certo "listar diz até quando vale o certificado"

recusa reeflua nova acme acme.example.test dono@acme.example.test --certificado-de-teste
cp /etc/reeflua/acme.env /tmp/antes.env
rm /srv/reeflua/empresas/acme/instalada  # como se tivesse parado no fim
reeflua nova acme acme.example.test dono@acme.example.test --certificado-de-teste >/dev/null
cmp /tmp/antes.env /etc/reeflua/acme.env
test "$(no_banco acme 'SELECT count(*) FROM auth_user')" = 1
certo "repetir a instalação não troca chave nem duplica administrador"

recusa_por "já é da empresa beta-sul" reeflua nova outra beta-sul.example.test dono@example.test --certificado-de-teste
test ! -e /etc/reeflua/outra.env
parte() { printf "$1%.0s" $(seq 60); }
recusa_por "o nginx recusou" reeflua nova comprida "$(parte a).$(parte b).$(parte c).example.test" dono@example.test --certificado-de-teste
test ! -e /etc/nginx/sites-enabled/reeflua-comprida
nginx -tq
systemctl restart nginx
da_200 acme
da_200 beta-sul
comprido="$(parte a).$(parte b).$(parte d).example.test"  # o de cima ficou com a empresa comprida
cp /etc/reeflua/acme.env /tmp/antes.env
cp /etc/nginx/sites-available/reeflua-acme /tmp/antes.site
rm /srv/reeflua/empresas/acme/instalada
recusa_por "DJANGO_ALLOWED_HOSTS e DJANGO_CSRF_TRUSTED_ORIGINS" reeflua nova acme "$comprido" dono@example.test --certificado-de-teste
sed -i "s/^DJANGO_ALLOWED_HOSTS=.*/DJANGO_ALLOWED_HOSTS=$comprido/" /etc/reeflua/acme.env
recusa_por "falta https://$comprido em DJANGO_CSRF_TRUSTED_ORIGINS" reeflua nova acme "$comprido" dono@example.test --certificado-de-teste
sed -i "s|^DJANGO_CSRF_TRUSTED_ORIGINS=.*|DJANGO_CSRF_TRUSTED_ORIGINS=https://$comprido|" /etc/reeflua/acme.env
recusa_por "a anterior voltou" reeflua nova acme "$comprido" dono@example.test --certificado-de-teste
cmp /tmp/antes.site /etc/nginx/sites-available/reeflua-acme
test -e /etc/nginx/sites-enabled/reeflua-acme
cp /tmp/antes.env /etc/reeflua/acme.env
touch /srv/reeflua/empresas/acme/instalada
systemctl restart reeflua@acme nginx
da_200 acme
da_200 beta-sul
certo "endereço repetido ou que o nginx recusa não atrapalha as outras empresas"

longo="$(printf 'l%.0s' $(seq 50))"  # com .example.test, 63 letras: o nginx de fábrica não liga com ele
nginx_surdo() {  # o systemctl diz que deu certo, e o nginx não faz o que está em $1
  cat >/usr/local/bin/systemctl <<FIM
#!/bin/sh
case "\$*" in $1) exit 0 ;; esac
exec /usr/bin/systemctl "\$@"
FIM
  chmod 755 /usr/local/bin/systemctl
}
nginx_surdo '"reload nginx" | "restart nginx"'
recusa_por "não respondeu pelo nginx" reeflua nova longa "$longo.example.test" dono@example.test --certificado-de-teste
recusa grep -qF "está no ar" /tmp/saida
test ! -e /srv/reeflua/empresas/longa/instalada
test ! -e /etc/nginx/sites-enabled/reeflua-longa
da_200 acme
nginx_surdo '"reload nginx"'
reeflua nova longa "$longo.example.test" dono@example.test --certificado-de-teste >/tmp/saida
rm /usr/local/bin/systemctl
hash -r
grep -qF "Reiniciando o nginx" /tmp/saida
grep -qF "acrescentar Gestor Administrativo" /tmp/saida
da_200 "$longo"
da_200 acme
certo "nginx que não adota a configuração reinicia, ou a instalação para e diz"
certo "endereço comprido abre"

# O certificado renovado: o certbot chama este arquivo com a pasta em RENEWED_LINEAGE.
gancho=/etc/letsencrypt/renewal-hooks/deploy/reeflua
renovar() {
  local pasta=/etc/reeflua/certificados/acme
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=renovado" -addext "subjectAltName=DNS:acme.example.test" \
    -keyout "$pasta/privkey.pem" -out "$pasta/fullchain.pem" 2>/dev/null
  RENEWED_LINEAGE="$pasta" "$gancho"
}
marca() { openssl x509 -noout -fingerprint -sha256; }
mostrado() { { openssl s_client -connect 127.0.0.1:443 -servername "$1.example.test" </dev/null 2>/dev/null || true; } | marca; }
em_uso() {  # um processo antigo do nginx ainda pode responder por um instante
  for _ in $(seq 6); do
    [ "$(mostrado acme)" != "$(marca </etc/reeflua/certificados/acme/fullchain.pem)" ] || return 0
    sleep 0.5
  done
  return 1
}
nginx_desde() { systemctl show -P InvocationID nginx; }  # muda quando ele para ou reinicia
da_beta="$(mostrado beta-sul)"

# Um arquivo com dois blocos, cada um com o seu certificado: só o que renovou é conferido.
bloco() {
  echo "server { listen 443 ssl; listen [::]:443 ssl;"
  printf '    server_name %s.example.test;\n    ssl_certificate %s/fullchain.pem;\n    ssl_certificate_key %s/privkey.pem;\n}\n' \
    "$1" "/etc/reeflua/certificados/$2" "/etc/reeflua/certificados/$2"
}
{ bloco um acme; bloco dois beta-sul; } >/etc/nginx/sites-enabled/reeflua-dupla
antes="$(nginx_desde)"
renovar
em_uso
test "$(nginx_desde)" = "$antes"
rm /etc/nginx/sites-enabled/reeflua-dupla
systemctl reload nginx
sleep 1  # relida antes de o próximo certificado ser gravado
certo "certificado renovado entra em uso sem reiniciar o nginx"

antes="$(nginx_desde)"
nginx_surdo '"reload nginx") ! mkdir /tmp/ja-foi-surdo 2>/dev/null || exit 0 ;; nada'  # só na primeira vez
renovar
em_uso
test "$(nginx_desde)" = "$antes"
nginx_surdo '"reload nginx"'
renovar >/tmp/saida 2>&1
grep -qF "Reiniciando o nginx" /tmp/saida
em_uso
nginx_surdo '"reload nginx" | "restart nginx"'
recusa_por "nem reiniciado" renovar
recusa em_uso
rm /usr/local/bin/systemctl
hash -r
echo 'recusado;' >/etc/nginx/conf.d/ruim.conf
antes="$(nginx_desde)"
recusa_por "Nada foi reiniciado" renovar
rm /etc/nginx/conf.d/ruim.conf
test "$(nginx_desde)" = "$antes"
da_200 beta-sul
renovar
em_uso
certo "se o nginx não adota o certificado, o gancho o reinicia, ou para e diz"

# Outro programa pega a 443 do IPv6 antes do nginx: ele segue atendendo no IPv4, e não ligaria de novo.
sed -i 's/^    listen \[::\]:443 ssl;$/    #&/' /etc/nginx/sites-available/reeflua-*
systemctl restart nginx
nsenter --net="$rede" python3 -c '
import socket, time
porta = socket.socket(socket.AF_INET6)
porta.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
porta.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
porta.bind(("::", 443))
porta.listen()
time.sleep(900)
' >/dev/null 2>&1 &
outro=$!
for _ in $(seq 20); do ! ss -Hltnp '( sport = :443 )' | grep -q python3 || break; sleep 0.5; done
ss -Hltnp '( sport = :443 )' | grep python3
sed -i 's/^    #\(    listen \[::\]:443 ssl;\)$/\1/' /etc/nginx/sites-available/reeflua-*
antes="$(nginx_desde)"
recusa_por "O nginx não foi reiniciado" renovar
test "$(nginx_desde)" = "$antes"
recusa em_uso
da_200 acme
da_200 beta-sul
da_200 "$longo"
kill "$outro"
wait "$outro" || true
renovar
em_uso
test "$(nginx_desde)" = "$antes"
certo "com a porta presa por outro programa, o nginx não reinicia e as empresas continuam no ar"

systemctl stop nginx
renovar 2>&1 | grep -F "está parado"
recusa systemctl is-active -q nginx
systemctl start nginx
da_200 acme
em_uso
test "$(mostrado beta-sul)" = "$da_beta"
certo "nginx parado de propósito continua parado, e a outra empresa segue com o certificado dela"

recusa runuser -u rf-beta-sul -- psql -XAt -d rf-acme -c 'SELECT 1' 2>/dev/null
recusa runuser -u rf-beta-sul -- ls /srv/reeflua/empresas/acme/arquivos 2>/dev/null
recusa runuser -u rf-beta-sul -- cat /etc/reeflua/acme.env 2>/dev/null
recusa runuser -u rf-beta-sul -- curl -sS --unix-socket /run/reeflua-acme/web.sock http://localhost/ 2>/dev/null
certo "uma empresa não alcança a outra"

reeflua comando acme shell -c "
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from intra.models import ItemReembolso, SolicitacaoReembolso
pedido = SolicitacaoReembolso.objects.create(user=User.objects.get(), cod_despesa='1', valor_total=10, nome_gestor='g@example.test')
item = ItemReembolso.objects.create(solicitacao=pedido, tipo_despesa='X', descricao='prova', valor=10)
item.anexo.save('nota.pdf', ContentFile(b'%PDF-1.4 prova'))
"
comprovante() { find /srv/reeflua/empresas/acme/arquivos -type f | head -n 1; }
test -n "$(comprovante)"
systemctl start reeflua-tarefas@acme.service
ls /srv/reeflua/empresas/acme/copias/*.reeflua
systemctl is-active reeflua-tarefas@acme.timer
certo "tarefas do dia rodam e a cópia sai"

reeflua comando acme exportar_dados /srv/reeflua/empresas/acme/saida/tudo
test -s /srv/reeflua/empresas/acme/saida/tudo/dados.xlsx
grep -rq '%PDF-1.4 prova' /srv/reeflua/empresas/acme/saida/tudo/comprovantes
certo "comando com as variáveis da empresa"

copia="$(basename "$(find /srv/reeflua/empresas/acme/copias -name '*.reeflua' | sort | tail -n 1)")"
no_banco acme "UPDATE auth_user SET first_name = 'depois da copia'"
antes="$(nascimento acme)"
reeflua restaurar acme "$copia"
recusa_por "use: reeflua restaurar" reeflua restaurar acme --confirmar
recusa_por "use: reeflua restaurar" reeflua restaurar acme "" --confirmar
recusa_por "O banco de acme não mudou" reeflua restaurar acme nao-existe --confirmar
echo outro >"$(comprovante)"  # o lugar já tem um arquivo diferente com o nome de um da cópia
recusa_por "O banco de acme não mudou" reeflua restaurar acme "$copia" --confirmar
test "$(no_banco acme "SELECT first_name FROM auth_user")" = "depois da copia"
test "$(nascimento acme)" = "$antes"
truncate -s 5T /tmp/grande.dump  # ocupa nada, e diz ter 5 TB
recusa_por "falta espaço em disco" reeflua restaurar acme /tmp/grande.dump --confirmar
rm /tmp/grande.dump
test "$(nascimento acme)" = "$antes"
certo "cópia que não serve ou não cabe não tira a empresa do ar"

rm "$(comprovante)"
reeflua restaurar acme "$copia" --confirmar
test -z "$(no_banco acme "SELECT first_name FROM auth_user")"
test -s "$(comprovante)"
recusa runuser -u rf-beta-sul -- psql -XAt -d rf-acme -c 'SELECT 1' 2>/dev/null
test "$(pagina acme /login/)" = 503
test "$(pagina beta-sul /login/)" = 200
systemctl start reeflua-tarefas@acme.service  # não roda enquanto está fechada
test "$(systemctl show -P ConditionResult reeflua-tarefas@acme.service)" = no
reeflua abrir acme --so-para 192.0.2.7
test "$(pagina acme /login/)" = 503
reeflua abrir acme --so-para 127.0.0.1
test "$(ls /srv/reeflua/empresas/acme/so-para)" = 127.0.0.1  # o de antes saiu
test "$(pagina acme /login/)" = 200
reeflua fechar acme
systemctl start reeflua@acme  # como num reinício do servidor
test "$(pagina acme /login/)" = 503
reeflua abrir acme
test "$(pagina acme /login/)" = 200
systemctl is-active reeflua-tarefas@acme.timer
certo "a cópia de segurança volta, fechada até alguém abrir"

cat >/usr/local/bin/systemctl <<'FIM'
#!/bin/sh
[ "$*" != "stop reeflua@acme" ] || { echo "queda de teste" >&2; exit 1; }
exec /usr/bin/systemctl "$@"
FIM
chmod 755 /usr/local/bin/systemctl
recusa_por "não conseguiu parar acme, e ela está FECHADA" reeflua fechar acme
rm /usr/local/bin/systemctl
hash -r
systemctl reset-failed reeflua@acme  # tantas partidas seguidas fariam o systemd recusar a próxima
test "$(pagina acme /login/)" = 503
reeflua abrir acme
test "$(pagina acme /login/)" = 200
certo "se o servidor não para a empresa, a mensagem diz que ela ficou fechada"

no_banco acme "UPDATE auth_user SET first_name = 'estragado'"
reeflua restaurar acme "$(find /srv/reeflua/empresas/acme/antes -name '*.dump' | sort | tail -n 1)" --confirmar
test "$(no_banco acme "SELECT first_name FROM auth_user")" = "depois da copia"
reeflua abrir acme
certo "o banco guardado antes de uma troca volta"

# Uma versão nova boa, e depois uma que estraga o banco no meio da atualização.
no_banco acme "UPDATE auth_user SET first_name = 'fica'"
inicial="$(versao_de acme)"
ultima="$(find intra/migrations -name '0*.py' -printf '%f\n' | sort | tail -n 1)"
cat >intra/migrations/9997_boa.py <<FIM
from django.db import migrations
class Migration(migrations.Migration):
    dependencies = [("intra", "${ultima%.py}")]
    operations = []
FIM
git add intra/migrations
git commit -qm "versao nova de teste"

cat >/usr/local/bin/psql <<'FIM'
#!/bin/sh
case "$*" in *"count(*) FROM pg_database"*) echo "queda de teste" >&2; exit 2 ;; esac
exec /usr/bin/psql "$@"
FIM
chmod 755 /usr/local/bin/psql
guardadas="$(ls /srv/reeflua/empresas/acme/antes)"
for acao in "atualizar acme" "restaurar acme $copia --usar-arquivos-que-ja-estao --confirmar"; do
  # shellcheck disable=SC2086
  recusa_por "a cópia do banco não saiu" reeflua $acao
  case "$acao" in restaurar*) diz="os comprovantes da cópia já estão na pasta" ;; *) diz="Nada mudou" ;; esac
  grep -qF "$diz" /tmp/saida
  test "$(versao_de acme)" = "$inicial"
  test "$(runuser -u postgres -- /usr/bin/psql -XAt -d rf-acme -c 'SELECT first_name FROM auth_user')" = fica
  test "$(pagina acme /login/)" = 200
  systemctl is-active reeflua-tarefas@acme.timer
  test "$(ls /srv/reeflua/empresas/acme/antes)" = "$guardadas"
done
rm /usr/local/bin/psql
certo "se o PostgreSQL não responde na hora da cópia, o banco fica como estava"

install -d /etc/systemd/system/reeflua-tarefas@acme.service.d
printf '[Service]\nExecStartPre=/bin/sleep 300\n' >/etc/systemd/system/reeflua-tarefas@acme.service.d/lento.conf
systemctl daemon-reload
systemctl start --no-block reeflua-tarefas@acme.service
sleep 2
recusa_por "tarefas do dia de acme estão rodando" reeflua atualizar acme
recusa_por "estão rodando. Nada mudou" reeflua restaurar acme "$copia" --usar-arquivos-que-ja-estao --confirmar
recusa grep -qF "Montando os dados" /tmp/saida
reeflua abrir acme --so-para 127.0.0.1
recusa_por "Espere terminarem. O acesso liberado com --so-para foi retirado" reeflua fechar acme
test "$(pagina acme /login/)" = 503
reeflua abrir acme
test "$(versao_de acme)" = "$inicial"
systemctl is-active reeflua-tarefas@acme.timer
systemctl stop reeflua-tarefas@acme.service
rm -r /etc/systemd/system/reeflua-tarefas@acme.service.d
systemctl daemon-reload
certo "não atualiza nem restaura por cima das tarefas do dia"

# Dois endereços, e a conexão de quem mandou atualizar cai no meio.
sed -i 's/^DJANGO_ALLOWED_HOSTS=.*/&,rh.acme.example.test/' /etc/reeflua/acme.env
timeout -s KILL 2 reeflua atualizar acme || true
sleep 1
espera_acabar
test "$(versao_de acme)" = "$(git rev-parse HEAD)"
test "$(versao_de beta-sul)" = "$inicial"
test "$(pagina acme /login/)" = 200
certo "atualiza uma empresa só, mesmo se a conexão cair"
recusa_por "mais antiga que o banco" reeflua atualizar acme "$inicial"
test "$(pagina acme /login/)" = 200
certo "não põe código antigo num banco que já mudou"

reeflua fechar acme
reeflua comando acme migrate intra "${ultima%.py}"
reeflua atualizar acme "$inicial"
test "$(versao_de acme)" = "$inicial"
test "$(pagina acme /login/)" = 503
recusa systemctl is-active reeflua-tarefas@acme.timer
reeflua abrir acme
test "$(pagina acme /login/)" = 200
test "$(no_banco acme "SELECT first_name FROM auth_user")" = fica
reeflua atualizar acme
certo "volta à versão anterior com a empresa fechada, e de novo à nova"

boa="$(versao_de acme)"
cat >intra/migrations/9998_estraga.py <<FIM
from django.db import migrations
class Migration(migrations.Migration):
    dependencies = [("intra", "9997_boa")]
    operations = [migrations.RunSQL("UPDATE auth_user SET first_name = 'estragado'")]
FIM
cat >intra/migrations/9999_falha.py <<'FIM'
from django.db import migrations
class Migration(migrations.Migration):
    dependencies = [("intra", "9998_estraga")]
    operations = [migrations.RunSQL("SELECT 1 / 0")]
FIM
git add intra/migrations
git commit -qm "versao de teste que falha"
recusa_por "voltou à versão e aos dados de antes" reeflua atualizar acme
como_antes
certo "migração que falha volta à versão e aos dados de antes"

git rm -q intra/migrations/9999_falha.py
echo 'raise RuntimeError("versao de teste que nao responde")' >>base/wsgi.py
git commit -qam "versao de teste que nao responde"
recusa_por "voltou à versão e aos dados de antes" reeflua atualizar acme
como_antes
certo "versão que muda o banco e não responde volta à versão e aos dados de antes"

git rm -q intra/migrations/9998_estraga.py
sed -i 's/^urlpatterns/raise_no_ligar = __import__("nao_existe")\nurlpatterns/' base/urls.py
git commit -qam "versao de teste que nao liga"
antes="$(nascimento acme)"
recusa_por "não liga com as variáveis" reeflua atualizar acme
test "$(nascimento acme)" = "$antes"
test "$(versao_de acme)" = "$boa"
test "$(pagina acme /login/)" = 200
certo "versão que não liga nem tira a empresa do ar"

test "$(pagina beta-sul /login/)" = 200
reeflua listar
