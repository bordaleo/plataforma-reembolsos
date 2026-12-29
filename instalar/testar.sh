#!/usr/bin/env bash
# Prova do roteiro numa máquina descartável: instala duas empresas do zero, atualiza uma e faz uma atualização falhar.
# Roda no GitHub (.github/workflows/instalar.yml). Não rode num servidor com empresas: ele cria e estraga coisas.
set -Eeuo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Só numa máquina descartável."; exit 1; }
trap 'echo "FALHOU na linha $LINENO"; journalctl -u "reeflua*" --no-pager | tail -n 80' ERR

export ORIGEM="$PWD"
git config --system --add safe.directory '*'
git config --global user.name teste
git config --global user.email teste@example.test
git checkout -q -B main

recusa() {  # "! comando" não para o roteiro quando o comando dá certo
  if "$@"; then echo "FALHOU: não podia dar certo: $*"; exit 1; fi
}
certo() { echo "certo: $*"; }
pagina() { curl -ksS --max-time 20 --resolve "$1.example.test:443:127.0.0.1" -o /tmp/pagina -w '%{http_code}' "https://$1.example.test$2"; }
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

bash instalar/reeflua.sh preparar
reeflua preparar  # repetir não estraga
for empresa in acme beta-sul; do
  reeflua nova "$empresa" "$empresa.example.test" "dono@$empresa.example.test" --certificado-de-teste
  test "$(pagina "$empresa" /login/)" = 200
  estatico="$(grep -o '/static/[^"]*\.css' /tmp/pagina | head -n 1)"
  test "$(pagina "$empresa" "$estatico")" = 200
  test "$(pagina "$empresa" /saude/)" = 200
done
certo "duas empresas no ar, do zero"

recusa reeflua nova acme acme.example.test dono@acme.example.test --certificado-de-teste
cp /etc/reeflua/acme.env /tmp/antes.env
rm /srv/reeflua/empresas/acme/instalada  # como se tivesse parado no fim
reeflua nova acme acme.example.test dono@acme.example.test --certificado-de-teste >/dev/null
cmp /tmp/antes.env /etc/reeflua/acme.env
test "$(no_banco acme 'SELECT count(*) FROM auth_user')" = 1
certo "repetir a instalação não troca chave nem duplica administrador"

recusa runuser -u rf-beta-sul -- psql -XAt -d rf-acme -c 'SELECT 1' 2>/dev/null
recusa runuser -u rf-beta-sul -- ls /srv/reeflua/empresas/acme/arquivos 2>/dev/null
recusa runuser -u rf-beta-sul -- cat /etc/reeflua/acme.env 2>/dev/null
recusa runuser -u rf-beta-sul -- curl -sS --unix-socket /run/reeflua-acme/web.sock http://localhost/ 2>/dev/null
certo "uma empresa não alcança a outra"

systemctl start reeflua-tarefas@acme.service
ls /srv/reeflua/empresas/acme/copias/*.reeflua
systemctl is-active reeflua-tarefas@acme.timer
certo "tarefas do dia rodam e a cópia sai"

reeflua comando acme exportar_dados /srv/reeflua/empresas/acme/saida/tudo
test -s /srv/reeflua/empresas/acme/saida/tudo/dados.xlsx
certo "comando com as variáveis da empresa"

copia="$(basename "$(find /srv/reeflua/empresas/acme/copias -name '*.reeflua' | sort | tail -n 1)")"
no_banco acme "UPDATE auth_user SET first_name = 'depois da copia'"
reeflua restaurar acme "$copia"
test "$(no_banco acme "SELECT first_name FROM auth_user")" = "depois da copia"
recusa reeflua restaurar acme nao-existe --confirmar
test "$(pagina acme /login/)" = 200
reeflua restaurar acme "$copia" --confirmar
test -z "$(no_banco acme "SELECT first_name FROM auth_user")"
recusa runuser -u rf-beta-sul -- psql -XAt -d rf-acme -c 'SELECT 1' 2>/dev/null
recusa systemctl is-active reeflua@acme
systemctl start reeflua@acme reeflua-tarefas@acme.timer
sleep 10
test "$(pagina acme /login/)" = 200
certo "a cópia de segurança volta"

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

install -d /etc/systemd/system/reeflua-tarefas@acme.service.d
printf '[Service]\nExecStartPre=/bin/sleep 300\n' >/etc/systemd/system/reeflua-tarefas@acme.service.d/lento.conf
systemctl daemon-reload
systemctl start --no-block reeflua-tarefas@acme.service
sleep 2
recusa reeflua atualizar acme
test "$(versao_de acme)" = "$inicial"
systemctl is-active reeflua-tarefas@acme.timer
systemctl stop reeflua-tarefas@acme.service
rm -r /etc/systemd/system/reeflua-tarefas@acme.service.d
systemctl daemon-reload
certo "não atualiza por cima das tarefas do dia"

# Dois endereços, e a conexão de quem mandou atualizar cai no meio.
sed -i 's/^DJANGO_ALLOWED_HOSTS=.*/&,rh.acme.example.test/' /etc/reeflua/acme.env
timeout -s KILL 2 reeflua atualizar acme || true
sleep 1
espera_acabar
test "$(versao_de acme)" = "$(git rev-parse HEAD)"
test "$(versao_de beta-sul)" = "$inicial"
test "$(pagina acme /login/)" = 200
certo "atualiza uma empresa só, mesmo se a conexão cair"
recusa reeflua atualizar acme "$inicial"
test "$(pagina acme /login/)" = 200
certo "não põe código antigo num banco que já mudou"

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
recusa reeflua atualizar acme
como_antes
certo "migração que falha volta à versão e aos dados de antes"

git rm -q intra/migrations/9999_falha.py
echo 'raise RuntimeError("versao de teste que nao responde")' >>base/wsgi.py
git commit -qam "versao de teste que nao responde"
recusa reeflua atualizar acme
como_antes
certo "versão que muda o banco e não responde volta à versão e aos dados de antes"

git rm -q intra/migrations/9998_estraga.py
sed -i 's/^urlpatterns/raise_no_ligar = __import__("nao_existe")\nurlpatterns/' base/urls.py
git commit -qam "versao de teste que nao liga"
recusa reeflua atualizar acme
test "$(versao_de acme)" = "$boa"
test "$(pagina acme /login/)" = 200
certo "versão que não liga nem tira a empresa do ar"

test "$(pagina beta-sul /login/)" = 200
reeflua listar
