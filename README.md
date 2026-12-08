# VMware Paths Validation para Windows

Ferramenta de validação de storage em ambientes VMware vSphere/vCenter. Ela coleta pela API do vSphere os adaptadores, LUNs e paths dos hosts ESXi de um cluster e gera um relatório HTML interativo, que também compara uma coleta anterior com a atual para validar migrações de storage.

## Sumário

- [Visão geral](#visão-geral)
- [Principais recursos](#principais-recursos)
- [Arquitetura e fluxo de execução](#arquitetura-e-fluxo-de-execução)
- [Requisitos](#requisitos)
- [Instalação](#instalação)
- [Configuração](#configuração)
- [Credenciais e Windows DPAPI](#credenciais-e-windows-dpapi)
- [Uso](#uso)
- [Parâmetros de linha de comando](#parâmetros-de-linha-de-comando)
- [Relatórios gerados](#relatórios-gerados)
- [Conteúdo do relatório](#conteúdo-do-relatório)
- [Validação de migração de storage](#validação-de-migração-de-storage)
- [Payload de baseline](#payload-de-baseline)
- [Detalhes da coleta](#detalhes-da-coleta)
- [Permissões no vCenter](#permissões-no-vcenter)
- [Segurança e privacidade](#segurança-e-privacidade)
- [Personalização do template](#personalização-do-template)
- [Solução de problemas](#solução-de-problemas)
- [Limitações conhecidas](#limitações-conhecidas)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Validação local](#validação-local)

## Visão geral

O `vmware-paths-validation.py` conecta-se a um vCenter por HTTPS, localiza um cluster pelo nome (ou todos os clusters) e coleta, para cada host ESXi:

- resumo do host: estado de conexão e energia, versão e build do ESXi, fabricante e modelo;
- storage adapters (HBAs) com os devices e paths de cada um;
- storage devices (LUNs) com capacidade, datastore, estado, adapters, Path Selection Policy e quantidade de paths;
- estado de cada path de multipathing.

O resultado é um arquivo HTML único e autocontido: CSS, JavaScript, ícones, páginas e dados ficam embutidos no documento, que pode ser aberto diretamente em um navegador, sem servidor web e sem acesso à internet.

Cada relatório também carrega um payload JSON oculto. Ao informar um relatório anterior com `--compare-with`, o script compara as duas coletas e gera uma página de **Validação de Migração**, útil antes e depois de trocas de storage, zoning ou SAN.

O projeto é voltado para **Windows**, pois usa a Windows Data Protection API (DPAPI) por meio de `ctypes` para proteger a senha armazenada localmente.

## Principais recursos

- Inventário de adapters, LUNs e paths por host, por adapter e por device.
- Relatório HTML autocontido, que funciona offline.
- Comparação antes/depois com classificação `OK`, `Atencao` ou `Divergencia` por host.
- Diff visual dos paths, com Runtime Names novos em verde e removidos em vermelho.
- Execução para um cluster ou para todos os clusters do vCenter (`--cluster all`).
- Tabelas ordenáveis e filtráveis, com cabeçalho fixo.
- Tema claro, escuro ou do sistema.
- Códigos de saída próprios para uso em tarefas agendadas.
- Armazenamento local da senha com Windows DPAPI.

## Arquitetura e fluxo de execução

```mermaid
flowchart TD
    A[Argumentos CLI] --> B[Carrega configuração e template]
    B --> C[Lê baseline opcional]
    C --> D[Decifra senha com Windows DPAPI]
    D --> E[Conecta ao vCenter]
    E --> F[Localiza o cluster pelo nome exato]
    F --> G[Coleta por host]
    G --> H[Resumo do host]
    G --> I[Storage adapters, devices e paths]
    G --> J[Storage devices]
    H --> K[Normalização e payload]
    I --> K
    J --> K
    C --> L[Comparação antes/depois]
    K --> L
    L --> M[Seções e tabelas HTML]
    K --> M
    M --> N["reports/&lt;cluster&gt;_&lt;timestamp&gt;.html"]
```

Fluxo da função `main()`:

1. `parse_args()` processa os argumentos da linha de comando.
2. `load_config()` carrega o arquivo INI; `get_debug_level()` lê o nível de log.
3. O template HTML é carregado antes da conexão, para que sua ausência seja detectada sem coletar nada.
4. Se `--compare-with` foi informado, `load_baseline()` lê o relatório anterior, também antes de conectar. Um caminho inválido é detectado imediatamente.
5. `get_credentials()` obtém host, porta, usuário e senha e, se necessário, cifra a senha com DPAPI.
6. `connect()` abre a sessão com o vCenter e `RetrieveContent()` obtém o inventário.
7. `find_cluster()` procura o cluster por correspondência exata de nome. Se não encontrar, `list_available_clusters()` lista os clusters disponíveis.
8. Com `--compare-with`, o cluster gravado no baseline é comparado ao cluster encontrado; se forem diferentes, o script encerra antes de coletar.
9. `collect_cluster()` coleta todos os hosts do cluster.
10. `write_cluster_report()` monta e grava o relatório.
11. A sessão é encerrada com `disconnect()` em um bloco `finally`, inclusive em retorno antecipado.

Com `--cluster all`, `list_clusters()` retorna todos os clusters ordenados por nome, e cada um é coletado e gravado em sequência na mesma sessão.

## Requisitos

### Plataforma

- Windows 10, Windows 11 ou Windows Server com suporte a Windows DPAPI.
- Acesso de rede HTTPS ao vCenter, normalmente na porta `443`.
- Navegador moderno para abrir o relatório HTML.

### Software

- Python 3 compatível com a versão do `pyVmomi` instalada.
- `pip`.
- Dependência Python declarada pelo projeto:

```text
pyvmomi==9.0.0.0
```

A geração do HTML usa somente a biblioteca padrão do Python. A única dependência externa é o `pyVmomi`.

### Acesso ao ambiente VMware

A máquina que executa o script precisa conseguir acessar:

```text
https://<vcenter>:<porta>/sdk
```

O script não altera objetos no vCenter. Ele autentica, lê inventário e configuração de storage e encerra a sessão.

## Instalação

Execute os comandos a partir da raiz do projeto.

### 1. Obter o código

```powershell
git clone <url-do-repositorio>
cd vmware-paths-validation-windows
```

### 2. Criar um ambiente virtual

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Prompt de Comando (`cmd.exe`):

```bat
python -m venv .venv
.venv\Scripts\activate.bat
```

Se a política de execução do PowerShell impedir a ativação, execute antes `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, ou use diretamente o Python do ambiente virtual:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe vmware-paths-validation.py --help
```

### 3. Instalar as dependências

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 4. Criar a configuração local

```powershell
Copy-Item .\vmware-paths-validation.conf.example .\vmware-paths-validation.conf
```

Depois, edite `vmware-paths-validation.conf` e preencha `host` e `user`. Esse arquivo está no `.gitignore` porque contém o endereço do vCenter, o usuário e a senha cifrada.

## Configuração

Por padrão, o script lê `vmware-paths-validation.conf` na mesma pasta dos arquivos Python. Outro arquivo pode ser informado com `--config`.

Exemplo para a primeira execução:

```ini
[vcenter]
host = vcenter.exemplo.local
port = 443
user = dominio\usuario
password =
password_enc =

[options]
debug_level = 1
verify_ssl = false
```

> Em arquivos INI, a barra invertida no nome do usuário não precisa ser duplicada. Mantenha o formato aceito pelo seu vCenter, como `DOMINIO\usuario` ou `usuario@dominio`.

O arquivo é lido sem interpolação (`ConfigParser(interpolation=None)`), portanto senhas contendo `%` são aceitas normalmente.

### Seção `[vcenter]`

| Opção | Obrigatória | Padrão | Descrição |
|---|---:|---:|---|
| `host` | Sim | vazio | FQDN ou endereço IP do vCenter. Não inclua `https://` nem `/sdk`. |
| `port` | Não | `443` | Porta HTTPS da API. |
| `user` | Sim | vazio | Usuário usado na autenticação. |
| `password` | Condicional | vazio | Senha em texto claro, usada apenas para entrada inicial. O script a cifra e esvazia este campo. |
| `password_enc` | Condicional | vazio | Senha cifrada em Base64 contendo um blob Windows DPAPI. Não deve ser criada manualmente. |

### Seção `[options]`

| Opção | Padrão | Valores | Descrição |
|---|---:|---|---|
| `debug_level` | `1` | `0`, `1`, `2` | Controla as mensagens no console. Veja [Níveis de log](#níveis-de-log). |
| `verify_ssl` | `false` | `true`, `false` | Com `true`, valida o certificado TLS do vCenter. Veja [Certificados TLS](#certificados-tls). |

### Níveis de log

| Nível | Comportamento |
|---:|---|
| `0` | Exibe apenas o caminho de cada relatório gerado. |
| `1` | Exibe também conexão, quantidade de hosts e comparação. |
| `2` | Inclui detalhes da coleta e das páginas adicionadas ao relatório. |

Avisos e erros são sempre exibidos, em qualquer nível, e vão para a saída de erro (`stderr`). As mensagens de log recebem horário no formato `HH:MM:SS`.

## Credenciais e Windows DPAPI

O script protege a senha com a Windows Data Protection API:

1. Na primeira execução, com `password` e `password_enc` vazios, solicita a senha no console (`getpass`, sem exibir o que é digitado). Alternativamente, a senha pode ser preenchida em texto claro em `password`.
2. `get_credentials()` chama `dpapi_protect()` e grava o valor cifrado em Base64 em `password_enc`.
3. O campo `password` é limpo automaticamente.
4. Nas execuções seguintes, `dpapi_unprotect()` recupera a senha de `password_enc`.

Se `password` estiver preenchido, ele tem prioridade sobre `password_enc` e o substitui. Se o console não for interativo (por exemplo, em uma tarefa agendada) e não houver senha no arquivo, o script encerra com erro.

A gravação preserva comentários e formatação: `_replace_password_fields()` substitui somente as linhas `password` e `password_enc` da seção `[vcenter]`, aceitando `=` ou `:` como separador. Se a linha `password_enc` não existir, ela é criada logo após `password`, para que a senha nunca seja apagada sem que a versão cifrada tenha sido gravada.

Características importantes:

- a senha cifrada fica vinculada ao **usuário Windows atual** e, normalmente, à máquina em que foi criada;
- copiar `password_enc` para outro usuário ou computador normalmente impede a decifragem;
- o arquivo de configuração não deve ser versionado, enviado por e-mail ou incluído em chamados;
- o blob DPAPI não é texto claro, mas ainda deve ser tratado como informação sensível e não substitui um cofre de segredos.

Para trocar ou regenerar a senha cifrada:

1. abra `vmware-paths-validation.conf`;
2. preencha `password`, ou limpe `password_enc` para receber o prompt;
3. execute o script com o mesmo usuário Windows que fará as execuções futuras;
4. confirme que `password` foi limpo e `password_enc` foi preenchido.

## Uso

### Ajuda

```powershell
python vmware-paths-validation.py --help
```

A ajuda termina sem conectar ao vCenter.

### Coletar um cluster

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO
```

### Coletar todos os clusters

Gera um relatório separado por cluster:

```powershell
python vmware-paths-validation.py --cluster all
```

Uma falha em um cluster é exibida em `stderr` e não interrompe os demais. Os relatórios já gerados são mantidos e, ao final, o script lista os clusters com falha.

### Usar outro arquivo de configuração

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO --config C:\config\vcenter.conf
```

### Comparar com um relatório anterior

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO --compare-with .\reports\CLUSTER-EXEMPLO_antes.html
```

Veja [Validação de migração de storage](#validação-de-migração-de-storage).

## Parâmetros de linha de comando

| Parâmetro | Obrigatório | Descrição |
|---|---:|---|
| `--help`, `-h` | Não | Exibe a ajuda e finaliza antes da conexão. |
| `--cluster` | Sim | Nome exato do cluster no vCenter, sem correspondência parcial. O valor especial `all` (sem diferenciar maiúsculas) processa todos os clusters, com um relatório por cluster. |
| `--config` | Não | Caminho para o arquivo `.conf`. Usa `vmware-paths-validation.conf` da pasta do projeto quando omitido. |
| `--compare-with` | Não | Relatório HTML anterior contendo o payload de baseline. Não pode ser combinado com `--cluster all`, pois o baseline corresponde a um único cluster. |

### Códigos de saída

| Código | Significado |
|---:|---|
| `0` | Relatório(s) gerado(s) sem problemas. |
| `1` | Erro: configuração, template, credencial, conexão, cluster não encontrado, baseline inválido ou falha de cluster. |
| `2` | Relatório(s) gerado(s), mas com divergência na validação ou host(s) com falha na coleta. |

Situações tratadas explicitamente:

| Situação | Comportamento |
|---|---|
| Arquivo de configuração inexistente | Mensagem em `stderr` indicando copiar o `.example`; retorno `1`. |
| Template HTML ausente | Mensagem em `stderr`; retorno `1`, antes de conectar. |
| Credencial ausente, inválida ou não decifrável | Mensagem em `stderr` com o erro real do DPAPI; retorno `1`. |
| Falha ao conectar ao vCenter | Mensagem em `stderr`; retorno `1`. |
| Cluster inexistente | Mensagem e lista de clusters disponíveis; retorno `1`. |
| `--cluster all` com `--compare-with` | Mensagem em `stderr`; retorno `1`, antes de conectar. |
| Arquivo de `--compare-with` inexistente ou ilegível | Mensagem em `stderr`; retorno `1`, antes de conectar. |
| Baseline de outro cluster | Mensagem em `stderr`; retorno `1`, antes de coletar. |
| Baseline sem JSON válido | Aviso e continuação sem comparação. |
| Nenhum host em comum com o baseline | Relatório gerado sem página de validação. |
| Falha na coleta de um host | Aviso em `stderr`; o host aparece como `erro na coleta` e os demais continuam; retorno `2`. |
| Falha em um cluster com `--cluster all` | Mensagem em `stderr`; os demais clusters continuam; retorno `1` ao final. |
| Validação com host em `Divergencia` | Relatório gerado e hosts divergentes listados em `stderr`; retorno `2`. |

Falhas inesperadas durante a consulta ou a geração não são absorvidas globalmente e podem produzir traceback. A sessão do vCenter, quando já aberta, ainda é encerrada pelo bloco `finally`.

## Relatórios gerados

Formato do nome:

```text
reports/<cluster>_AAAAMMDD_HHMMSS.html
```

Exemplo:

```text
reports/CLUSTER-EXEMPLO_20260923_103000.html
```

Comportamento:

- a pasta `reports/` é criada automaticamente;
- caracteres inválidos em nomes de arquivo do Windows (`< > : " / \ | ? *`) no nome do cluster são substituídos por `_`;
- se já existir um arquivo com o mesmo nome (duas execuções no mesmo segundo), é acrescentado um sufixo `_2`, `_3` etc., para que nenhum relatório seja sobrescrito;
- o caminho de cada relatório gerado é sempre exibido no console, qualquer que seja o `debug_level`.

## Conteúdo do relatório

### Visual

O layout segue o estilo de dashboard do Nuxt UI, com cinza "slate" e verde como cor de destaque:

- **Barra lateral:** logo, nome do cluster e menu com ícones. Hosts e Storage Adapters são grupos recolhíveis.
- **Barra superior:** título da página ativa e seletor de tema **claro / escuro / sistema**. A escolha fica salva no navegador (`localStorage`, chave `vpv-theme`); o padrão é claro.
- **Faixa de informações:** data de geração, cluster e vCenter.
- **Cards de estatísticas:** números de resumo com ícone; a cor indica o estado (verde, amarelo, vermelho, azul ou cinza).
- **Tabelas:** cabeçalho fixo ao rolar, ordenação por clique e filtro com contador de registros em tabelas com mais de 5 linhas.
- **Badges:** status em etiquetas coloridas, nas mesmas cores dos cards.

### Navegação

O documento funciona como uma mini-SPA: cada página é uma `<section class="page">`, o hash da URL identifica a página ativa e atualizar o navegador preserva a página. O menu expande automaticamente o host e o adapter relacionados à página ativa.

```text
Hosts do cluster
Validação de Migração        somente com baseline válido e hosts em comum
Host
  Storage Adapters
    vmhbaX
  Storage Devices
```

O nome do host leva à página `Resumo do Host`.

### Hosts do cluster

Cards no topo: total de hosts, hosts conectados (verde se todos, amarelo caso contrário), LUNs únicas do cluster (uma LUN compartilhada por vários hosts conta uma vez) e total de paths.

A tabela tem uma linha por host com:

- cluster e host;
- totais de LUNs e paths;
- estado de conexão e energia;
- versão e build do ESXi;
- fabricante e modelo.

### Resumo do Host

- cards com o total de LUNs, o total de paths e a quantidade de paths não saudáveis (fora de `active`/`standby`; vermelho quando maior que zero);
- tabela de devices com quantidade, Runtime Names e estados dos paths.

Quando há baseline, a tabela também:

- adiciona a coluna `Alteracao`;
- marca paths novos em verde e paths removidos em vermelho;
- inclui LUNs removidas como linhas com zero paths;
- classifica cada LUN como `Novo`, `Alterado`, `Sem alteracao`, `Removida` ou `N/A` (baseline antigo sem Runtime Names).

### Storage Adapters

Uma linha por HBA com modelo, tipo, estado, identificador e totais de targets, devices e paths. Cada adapter tem uma página de detalhe com duas tabelas:

- **Devices:** LUN, nome, capacidade, datastore e estado operacional;
- **Paths:** LUN, Runtime Name, target, status e device.

Tipos reconhecidos incluem Fibre Channel, FCoE, iSCSI, SAS, Block SCSI, Parallel SCSI, RDMA, PCIe e TCP/IP. Para Fibre Channel, os WWNs aparecem em hexadecimal separado por dois-pontos; para iSCSI, o identificador é o IQN.

### Storage Devices

Uma linha por device, agregando todos os adapters e paths relacionados:

- número e nome da LUN;
- capacidade;
- datastore;
- estado operacional;
- adapters que enxergam o device;
- Path Selection Policy, como retornada pela API (`VMW_PSP_FIXED`, `VMW_PSP_MRU`, `VMW_PSP_RR`);
- quantidade de paths.

As linhas são ordenadas numericamente pelo número da LUN (LUN 2 antes da LUN 10); devices sem número aparecem no fim.

### Ordenação e badges

Um clique no cabeçalho alterna entre ordem crescente e decrescente. Valores numéricos são ordenados como números; os demais usam ordenação natural. O filtro busca o texto em qualquer coluna.

| Cor | Classe | Exemplos |
|---|---|---|
| Verde | `status-online` | `online`, `active`, `connected`, `ok`, `novo` |
| Vermelho | `status-offline` | `offline`, `dead`, `disconnected`, `error`, `erro na coleta`, `lostCommunication`, `timeout`, `divergencia`, `removido` |
| Amarelo | `status-warning` | `standby`, `disabled`, `degraded`, `off`, `quiesced`, `alterado`, `atencao` |
| Cinza | `status-neutral` | `unknown`, `unknownState`, `sem alteracao` e valores não mapeados |

Quando uma célula contém vários estados separados por vírgula, cada estado recebe seu próprio badge.

## Validação de migração de storage

### Fluxo operacional

1. Execute o script antes da migração e preserve o HTML gerado.
2. Realize a alteração de storage.
3. Execute novamente com `--compare-with` apontando para o HTML anterior.
4. Analise a página `Validação de Migração` e o diff na página de cada host.

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO
# preservar o relatório gerado
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO --compare-with .\reports\CLUSTER-EXEMPLO_antes.html
```

### Chave da comparação

Os devices são indexados pelo `canonical_name`, o que permite correlacionar a mesma LUN entre duas coletas sem depender do nome de exibição nem do número local da LUN.

A comparação é feita somente para hosts presentes nos dois relatórios. Hosts exclusivos de cada lado, e hosts com falha na coleta, são listados separadamente na página de validação.

### Critérios

`compare_host_devices()` calcula:

- total de LUNs antes e depois;
- total de paths antes e depois;
- devices removidos e devices novos;
- mudanças na quantidade de paths por device;
- troca de Runtime Names mantendo a mesma quantidade;
- paths atuais com estado não saudável.

Estados saudáveis são exatamente `active` e `standby`, sem diferenciar maiúsculas e minúsculas e após remoção de espaços. Qualquer outro estado é considerado não saudável.

### Status do host

| Status | Regra |
|---|---|
| `Divergencia` | Algum device anterior desapareceu, algum device ficou com menos paths ou existe path atual fora de `active`/`standby`. |
| `Atencao` | Não há condição crítica, mas pelo menos um device manteve a quantidade e trocou um ou mais Runtime Names. |
| `OK` | Não há condição crítica nem troca de composição dos paths. |

Devices novos e aumento na quantidade de paths são informativos e não alteram o status do host. Isso é comum numa troca de SAN, em que as LUNs novas recebem `canonical_name` novos. A redução no total agregado de paths não é um critério próprio: a condição crítica correspondente é detectada pela redução de paths em cada device comum aos dois relatórios.

A página começa com cards contando os hosts comparados e quantos ficaram em `OK`, `Atencao` e `Divergencia`, seguidos da tabela-resumo por host. A seção `Detalhes: <host>` aparece para todo host com divergência, troca de paths ou alteração informativa; hosts sem alteração não ganham seção de detalhes.

### Compatibilidade com relatórios antigos

Se o baseline não contém o payload `vpv-data`, a comparação é ignorada e o relatório é gerado sem a página de validação.

Se o payload existe, mas seus devices não possuem `path_names`, ainda são comparados a presença dos devices, a quantidade de paths e a saúde dos paths atuais. Nesse caso não é possível apontar Runtime Names específicos, colorir paths adicionados/removidos nem detectar troca de paths com contagem inalterada.

## Payload de baseline

Todo relatório contém um elemento oculto:

```html
<script type="application/json" id="vpv-data">...</script>
```

`build_raw_data()` cria o conteúdo com esta estrutura:

```json
{
  "cluster": "CLUSTER-EXEMPLO",
  "generated_at": "23/09/2026 10:30:00",
  "hosts": {
    "esxi01.exemplo.local": [
      {
        "canonical_name": "naa.6000...",
        "name": "Vendor Fibre Channel Disk",
        "lun": 10,
        "paths": 4,
        "path_statuses": ["active", "active", "standby", "standby"],
        "path_names": [
          "vmhba1:C0:T1:L10",
          "vmhba2:C0:T1:L10"
        ],
        "datastore": "DS_EXEMPLO",
        "adapter": "vmhba1, vmhba2"
      }
    ]
  }
}
```

O JSON serve somente para transportar dados entre execuções. `extract_embedded_data()` localiza a tag, desserializa o conteúdo e retorna `None` quando a tag não existe ou o JSON é inválido. Antes de incorporar o JSON ao HTML, `SiteBuilder.render()` troca `</` por `<\/` para impedir que um valor feche a tag `<script>` prematuramente.

Preserve o HTML anterior sem alterações para manter o baseline íntegro.

## Detalhes da coleta

### Leituras ao vCenter

No pyVmomi, cada acesso a uma propriedade de um managed object (como `host.config`, `host.name` ou `datastore.info`) é uma chamada de rede ao vCenter. Por isso:

- `host.name` e `host.config` (que é grande) são lidos uma única vez por host, e `host.config.storageDevice` é repassado às funções de coleta;
- o resumo do host vem de uma única leitura de `host.summary`;
- as informações de datastore ficam em cache por `moId`, de modo que datastores compartilhados entre os hosts do cluster são consultados uma única vez.

A falha na coleta de um host não interrompe os demais: o host aparece no relatório com o estado `erro na coleta` (badge vermelho) e sem LUNs, e fica fora do payload de baseline e da comparação.

### Resolução dos campos Link da API

Algumas propriedades do schema vSphere são referências do tipo `Link`, que o pyVmomi entrega como strings contendo apenas a chave do objeto. O script cria mapas para resolvê-las:

- `scsi_lun_by_key`: chave do `ScsiLun` para o objeto completo;
- `topology_by_key`: chave do HBA para sua interface na topologia SCSI;
- `adapter_device_by_key`: chave do HBA para o nome `vmhbaX`;
- `lun_number_by_device_key`: chave do device para o número da LUN.

Essa resolução conecta as quatro estruturas do inventário de storage:

```text
hostBusAdapter <-> scsiTopology <-> multipathInfo <-> scsiLun
```

### Adapters, devices e paths

- `collect_host_storage_adapters()` percorre `storageDevice.hostBusAdapter` e produz, para cada HBA, o resumo, os devices visíveis e os paths associados.
- `collect_adapter_devices()` usa a topologia SCSI para deduplicar devices, resolve o `ScsiLun`, calcula a capacidade em GiB e associa o device ao datastore VMFS.
- `collect_adapter_paths()` percorre `multipathInfo` e filtra os paths pelo HBA.
- `collect_host_storage_devices()` gera uma linha consolidada por LUN de `storageDevice.multipathInfo.lun`.

O número da LUN é extraído do Runtime Name pela expressão `:C<canal>:T<target>:L<lun>` no final do valor. Quando a API não fornece um identificador de target reconhecido, é usado `T<número>` como fallback.

O estado de cada path vem de `path.state`, com `path.pathState` (obsoleto desde o vSphere 4.0) apenas como fallback.

A API devolve o WWN Fibre Channel como inteiro de 64 bits com sinal; o valor é convertido para sem sinal antes da formatação, para que WWNs com o bit mais alto ligado não apareçam negativos.

### Associação com datastores

`_build_datastore_by_diskname()` percorre os datastores do host e considera os extents VMFS: cada `extent.diskName` é associado ao nome do datastore. Um disco associado a mais de um nome mostra os nomes em ordem alfabética, separados por vírgula. Datastores sem informação VMFS ou cuja leitura falha são ignorados; sem associação, o relatório mostra `N/A`.

### Campos internos

As linhas de devices mantêm campos não exibidos na tabela:

| Campo | Uso |
|---|---|
| `_canonical_name` | Chave estável para comparar a mesma LUN entre execuções. |
| `_path_statuses` | Avaliação da saúde dos paths. |
| `_path_names` | Identificação dos Runtime Names adicionados ou removidos. |

## Permissões no vCenter

Use uma conta dedicada com privilégios mínimos de leitura. A conta precisa conseguir visualizar e consultar:

- inventário de clusters e hosts;
- resumo e configuração dos hosts;
- storage adapters, storage devices, topologia SCSI e multipath;
- datastores e seus extents VMFS.

## Segurança e privacidade

### Certificados TLS

Por padrão (`verify_ssl = false`), o certificado do vCenter não é validado. Isso permite conexão com certificados autoassinados, mas não protege contra interceptação por um endpoint não confiável; nesse modo, execute o script apenas em redes e estações confiáveis.

Para validar o certificado contra as autoridades confiáveis do sistema:

```ini
[options]
verify_ssl = true
```

### Dados sensíveis nos relatórios

O relatório contém informações operacionais sensíveis, incluindo:

- nomes de hosts, adapters e datastores;
- WWNs, IQNs e identificadores de LUNs;
- topologia de paths e estado do multipathing.

Trate `reports/` como conteúdo confidencial. O projeto já ignora `reports/` e `vmware-paths-validation.conf` no Git; confira com `git status` antes de cada commit. Isso não substitui controles de acesso, retenção e descarte seguro.

### Dados omitidos

- A senha do vCenter nunca é inserida no HTML.
- Todos os valores vindos do vCenter ou do baseline são escapados antes de entrar no HTML.

## Personalização do template

O template padrão é:

```text
templates/report_template.html
```

É um HTML comum, que pode ser aberto direto no navegador para ajustar o visual. Os marcadores no formato `{{NOME}}` são substituídos em uma única passada por `fill_template()`, de modo que um valor contendo um texto como `{{SECTIONS}}` nunca é substituído de novo:

| Marcador | Conteúdo |
|---|---|
| `PAGE_TITLE` | Título da aba do navegador. |
| `CLUSTER_NAME` | Nome do cluster na barra lateral. |
| `SIDEBAR` | Itens do menu lateral (`_build_sidebar()`). |
| `TOOLBAR` | Faixa "Gerado em / Cluster / vCenter". |
| `SECTIONS` | Páginas do relatório (`<section class="page">`). |
| `DATA_SCRIPT` | Payload JSON de baseline. |

Para mudar cores, espaçamentos ou comportamento da página, edite o template; para mudar o conteúdo das páginas, edite `vmware-paths-validation.py`. O JavaScript do template depende do id da página inicial (`page-index`, igual a `INDEX_PAGE_ID`) e das classes geradas pelo Python (`page`, `tab-btn`, `nav-group`, `table-block`, `report-table` etc.). A pasta `templates/` precisa estar ao lado de `html_report.py`.

## Solução de problemas

### Arquivo de configuração não encontrado

Copie o modelo e preencha `host` e `user`:

```powershell
Copy-Item .\vmware-paths-validation.conf.example .\vmware-paths-validation.conf
```

Se o arquivo estiver em outro local, informe-o com `--config`.

### `Erro ao obter credenciais do arquivo de configuracao`

- `host` ou `user` vazios em `[vcenter]`;
- seção `[vcenter]` ausente;
- execução não interativa sem `password` nem `password_enc`;
- `password_enc` criado por outro usuário Windows ou em outra máquina. Limpe `password_enc` e gere-o novamente com o usuário correto.

### `Falha ao conectar no vCenter`

O motivo aparece na própria mensagem. Verifique:

- DNS/FQDN e porta;
- conectividade HTTPS e bloqueios de firewall ou proxy;
- usuário, senha e bloqueio da conta;
- certificado inválido para o `host`, quando `verify_ssl = true`.

### `Cluster '...' nao encontrado no vCenter`

O nome é comparado de forma exata. Use um dos nomes da lista de clusters disponíveis exibida logo abaixo da mensagem.

### Página de validação não aparece

- o baseline não contém o payload `vpv-data` (relatório de versão antiga ou HTML alterado);
- não há hosts em comum entre o baseline e a coleta atual.

### Datastore aparece como `N/A`

O device não tem extent VMFS associado (por exemplo, RDM ou LUN ainda sem datastore) ou a leitura do datastore falhou.

## Limitações conhecidas

- A proteção da senha depende do Windows DPAPI.
- A validação TLS está desabilitada por padrão (habilite com `verify_ssl = true`).
- O cluster é procurado por nome exato.
- A associação com datastore considera apenas extents VMFS disponíveis em `datastore.info.vmfs`.
- Relatórios antigos sem `path_names` oferecem uma comparação menos detalhada.
- Estados diferentes de `active` e `standby` são tratados como não saudáveis, mesmo que o ambiente use outro estado aceitável por convenção local.
- O relatório é uma fotografia do momento da consulta; mudanças durante a coleta podem produzir uma visão não totalmente atômica entre hosts.

## Estrutura do projeto

```text
vmware-paths-validation-windows/
├── vmware-paths-validation.py            # ponto de entrada, coleta e comparação
├── vcenter_config.py                     # configuração, DPAPI e conexão
├── html_report.py                        # geração do HTML e payload de baseline
├── templates/
│   └── report_template.html
├── requirements.txt
├── vmware-paths-validation.conf.example  # modelo de configuração
├── vmware-paths-validation.conf          # local, ignorado pelo Git
├── reports/                              # gerado localmente, ignorado pelo Git
├── .gitignore
└── README.md
```

| Arquivo | Responsabilidade |
|---|---|
| `vmware-paths-validation.py` | Processa os argumentos, coordena a conexão, localiza o cluster, coleta e normaliza os dados, executa a comparação e monta as páginas. |
| `vcenter_config.py` | Lê o arquivo `.conf`, protege e recupera a senha com DPAPI e abre/encerra a sessão pyVmomi. |
| `html_report.py` | Gera menu lateral, faixa de informações, seções, tabelas, cards, badges e o payload de baseline, e os insere no template. |
| `templates/report_template.html` | Estrutura da página, CSS (temas claro/escuro) e JavaScript (navegação, ordenação, filtro, tema). |
| `vmware-paths-validation.conf.example` | Modelo do arquivo de configuração, sem dados reais. |
| `vmware-paths-validation.conf` | Credenciais e opções locais. |
| `reports/` | Relatórios produzidos em execução. |

### Principais funções

`vmware-paths-validation.py`:

| Função | Papel |
|---|---|
| `parse_args()` | Define a interface CLI. |
| `find_cluster()` | Localiza um cluster pelo nome exato. |
| `list_clusters()` | Retorna todos os clusters ordenados por nome (`--cluster all`). |
| `list_available_clusters()` | Lista nomes de clusters para diagnóstico. |
| `collect_cluster()` | Coleta todos os hosts de um cluster. |
| `write_cluster_report()` | Monta e grava o relatório HTML de um cluster. |
| `collect_host_summary()` | Coleta dados gerais do host. |
| `collect_host_storage_adapters()` | Consolida resumo, devices e paths por HBA. |
| `collect_adapter_devices()` | Resolve e lista as LUNs visíveis por adapter. |
| `collect_adapter_paths()` | Filtra os paths associados a um HBA. |
| `collect_host_storage_devices()` | Consolida storage por device/LUN. |
| `_normalize_device_rows()` | Converte dados internos para o schema do baseline. |
| `build_raw_data()` | Monta o payload JSON do relatório atual. |
| `compare_host_devices()` | Calcula diferenças entre baseline e coleta atual. |
| `build_validation_content()` | Monta o conteúdo da página de validação. |
| `build_lun_paths_rows()` | Monta o resumo de LUNs e o diff visual dos paths. |
| `load_baseline()` | Lê o relatório de `--compare-with` antes da conexão. |
| `main()` | Coordena todo o fluxo. |

`vcenter_config.py`:

| Função | Papel |
|---|---|
| `load_config()` | Lê o arquivo INI. |
| `get_debug_level()` | Retorna a verbosidade configurada. |
| `get_verify_ssl()` | Indica se o certificado TLS do vCenter deve ser validado. |
| `get_credentials()` | Obtém as credenciais, solicita a senha quando ausente e a persiste cifrada com DPAPI. |
| `dpapi_protect()` / `dpapi_unprotect()` | Cifra e decifra a senha no Windows. |
| `connect()` / `disconnect()` | Gerencia a sessão pyVmomi. |

`html_report.py`:

| Função/classe | Papel |
|---|---|
| `SiteBuilder` | Registra hosts, acumula seções e renderiza o HTML completo. |
| `render_table()` | Gera tabelas ordenáveis, filtráveis e com badges. |
| `render_stat_cards()` | Gera os cards de estatísticas. |
| `fill_template()` | Substitui os marcadores do template. |
| `extract_embedded_data()` | Recupera o JSON de um relatório anterior. |
| `RawHTML` | Marca conteúdo já escapado para inserção direta em uma célula. |
| `slugify()` e funções `*_page_id()` | Criam IDs estáveis para páginas e links. |

## Validação local

### Conferir a ajuda sem acessar o vCenter

```powershell
python vmware-paths-validation.py --help
```

### Conferir a dependência instalada

```powershell
python -m pip show pyvmomi
```

### Teste funcional

Um teste funcional exige acesso autorizado ao vCenter:

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO
```

Confirme ao final:

1. ausência de erro de conexão;
2. criação de `reports/CLUSTER-EXEMPLO_*.html`;
3. abertura das páginas e tabelas no navegador;
4. ausência de senha em texto claro no arquivo de configuração.

Para testar a validação de migração, execute novamente informando o relatório anterior:

```powershell
python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO --compare-with .\reports\CLUSTER-EXEMPLO_<timestamp>.html
```

Sem alterações no storage entre as duas execuções, todos os hosts devem aparecer como `OK` e o código de saída deve ser `0`.
