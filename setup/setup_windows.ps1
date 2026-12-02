# ============================================================
#  CONSTRU-TRANS - Instalador para Windows (PowerShell)
#  Uso:  .\setup\setup_windows.ps1 [-Dev] [-Seed] [-ResetDb]
#  Configura el entorno virtual, instala dependencias y prepara la base de datos.
# ============================================================
param(
    [switch]$Dev,
    [switch]$Seed,
    [switch]$ResetDb
)

$ErrorActionPreference = "Stop"

$scriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location $projectRoot

# Mostrar banner ASCII a color de Constru-Trans al iniciar el setup
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $bannerPath = Join-Path $scriptDir "banner_logo.txt"
    if (Test-Path $bannerPath) {
        Get-Content -Path $bannerPath -Raw -Encoding UTF8 | Write-Host
    }
} catch {}

# ---------- Colores y utilidades de salida ----------
function Write-Ok    { param([string]$m) Write-Host "[  OK  ] $m" -ForegroundColor Green }
function Write-Warn  { param([string]$m) Write-Host "[ AVISO ] $m" -ForegroundColor Yellow }
function Write-Err   { param([string]$m) Write-Host "[ ERROR ] $m" -ForegroundColor Red }
function Write-Section {
    param([string]$title)
    Write-Host ""
    Write-Host "================================================================" -ForegroundColor Cyan
    Write-Host " $title" -ForegroundColor Blue
    Write-Host "================================================================" -ForegroundColor Cyan
}

function Test-PythonVenv {
    param([string]$PythonPath)
    if (-not $PythonPath) { return $null }
    if (-not (Test-Path $PythonPath -PathType Leaf)) { return $null }
    $probe = "import sys; print(sys.version.split()[0]); raise SystemExit(0 if sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix else 1)"
    try {
        $out = & $PythonPath -c $probe 2>&1
        if ($LASTEXITCODE -eq 0) { return ($out | Select-Object -Last 1).ToString().Trim() }
    } catch { return $null }
    return $null
}

function Test-PythonBase {
    param([string]$Command, [string[]]$Arguments)
    $probe = "import sys; print(sys.version.split()[0]); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    try {
        $all = @($Arguments) + @("-c", $probe)
        $out = & $Command @all 2>&1
        if ($LASTEXITCODE -eq 0) { return ($out | Select-Object -Last 1).ToString().Trim() }
    } catch { return $null }
    return $null
}

$venvPath = $null
$venvPython = $null
$pythonVersion = $null

# 1) Entorno virtual ya activado dentro del proyecto
if ($env:VIRTUAL_ENV) {
    $activo = [System.IO.Path]::GetFullPath($env:VIRTUAL_ENV).TrimEnd("\")
    if ($activo.StartsWith($projectRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $cand = Join-Path $activo "Scripts\python.exe"
        $v = Test-PythonVenv $cand
        if ($v) { $venvPath = $activo; $venvPython = $cand; $pythonVersion = $v; Write-Ok "Se reutiliza el entorno activo: $venvPath" }
    }
}

# 2) Entornos existentes en la carpeta del proyecto
if (-not $venvPython) {
    $candidatos = @((Join-Path $projectRoot ".venv"), (Join-Path $projectRoot "venv"))
    $candidatos += Get-ChildItem -Path $projectRoot -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like ".venv-*" } | Sort-Object Name | ForEach-Object { $_.FullName }

    foreach ($c in $candidatos) {
        $v = Test-PythonVenv (Join-Path $c "Scripts\python.exe")
        if ($v) { $venvPath = $c; $venvPython = Join-Path $c "Scripts\python.exe"; $pythonVersion = $v; Write-Ok "Se reutiliza el entorno existente: $venvPath"; break }
    }
}

# 3) Crear uno nuevo
if (-not $venvPython) {
    $baseCmd = $null; $baseArgs = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($ver in @("-3.12", "-3.11", "-3.13", "-3.14")) {
            $v = Test-PythonBase "py" @($ver)
            if ($v) { $baseCmd = "py"; $baseArgs = @($ver); $pythonVersion = $v; break }
        }
    }
    if (-not $baseCmd -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $v = Test-PythonBase "python" @()
        if ($v) { $baseCmd = "python"; $baseArgs = @(); $pythonVersion = $v }
    }
    if (-not $baseCmd) {
        Write-Err "No se encontro Python 3.11 o superior."
        Write-Warn "Instalalo desde https://www.python.org/downloads/ (marca 'Add python.exe to PATH') y vuelve a ejecutar el setup."
        exit 1
    }

    $venvPath = Join-Path $projectRoot ".venv"
    if (Test-Path $venvPath) {
        Write-Err "$venvPath existe pero no contiene un Python valido. No se borro nada."
        Write-Warn "Renombralo o eliminalo y vuelve a ejecutar el setup."
        exit 1
    }
    Write-Host "[INFO] Creando $venvPath con Python $pythonVersion ..." -ForegroundColor Gray
    & $baseCmd @baseArgs -m venv $venvPath
    if ($LASTEXITCODE -ne 0) { Write-Err "No se pudo crear el entorno virtual."; exit 1 }
    $venvPython = Join-Path $venvPath "Scripts\python.exe"
    if (-not (Test-PythonVenv $venvPython)) { Write-Err "El entorno recien creado no es valido."; exit 1 }
    Write-Ok "Entorno virtual creado"
}

# ---------- [2/6] DEPENDENCIAS --------------------------------
Write-Section "[2/6] Instalando dependencias..."
& $venvPython -m pip install --upgrade pip > $null
& $venvPython -m pip install --prefer-binary -r (Join-Path $projectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Err "Fallo la instalacion de dependencias. Revisa tu conexion a Internet."
    exit 1
}
Write-Ok "Dependencias instaladas"

if ($Dev) {
    Write-Host "[INFO] Instalando herramientas de desarrollo..." -ForegroundColor Gray
    & $venvPython -m pip install --prefer-binary -r (Join-Path $projectRoot "requirements\dev.txt")
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "Herramientas de desarrollo instaladas"
        # Verificación inicial de Ruff
        if (& $venvPython -m ruff --version) {
            Write-Ok "Ruff verificado"
        }
    } else {
        Write-Warn "Fallaron las dependencias de desarrollo; el proyecto sigue operativo."
    }
}

# ---------- [3/6] CONFIGURACION -----------------------------
Write-Section "[3/6] Configurando el archivo .env ..."
$envPath = Join-Path $projectRoot ".env"

# Credenciales compartidas: se clonan desde el repositorio Neon y sobrescriben el .env.
# Se ejecuta siempre; si falla la red, se avisa y el setup continua.
$neonRepoUrl  = "https://github.com/Pato0139/Neon.git"
$neonTempDir  = Join-Path $projectRoot "temp_neon_repo"
$envDesdeNeon = $false

Write-Host "[INFO] Obteniendo credenciales desde el repositorio Neon..." -ForegroundColor Gray
if (Get-Command git -ErrorAction SilentlyContinue) {
    if (Test-Path $neonTempDir) { Remove-Item $neonTempDir -Recurse -Force -ErrorAction SilentlyContinue }

    $eapPrevio = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & git clone --depth 1 $neonRepoUrl $neonTempDir *> $null
    $clonOk = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $eapPrevio

    if ($clonOk) {
        $neonEnv = Join-Path $neonTempDir ".env.example"
        if (Test-Path $neonEnv) {
            Copy-Item $neonEnv $envPath -Force
            $envDesdeNeon = $true
            Write-Ok ".env sobrescrito con las credenciales de Neon"
        } else {
            Write-Warn "El repositorio Neon no contiene .env.example"
        }
    } else {
        Write-Warn "No se pudo clonar el repositorio de credenciales (revisa tu conexion a Internet)"
    }
    Remove-Item $neonTempDir -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Write-Warn "Git no esta instalado: no se pudieron clonar las credenciales de Neon"
}

if (-not $envDesdeNeon) {
    if (-not (Test-Path $envPath)) {
        $plantilla = Join-Path $projectRoot ".env.example"
        if (Test-Path $plantilla) {
            Copy-Item $plantilla $envPath -Force
            Write-Ok ".env creado desde .env.example"
        } else {
            New-Item -ItemType File -Path $envPath -Force | Out-Null
            Write-Ok ".env vacio creado (no se encontro .env.example)"
        }
    } else {
        Write-Ok "Se conserva el .env existente"
    }
}

# SECRET_KEY estable
$necesitaClave = $true
$contenido = Get-Content $envPath -Encoding UTF8 -ErrorAction SilentlyContinue
foreach ($linea in $contenido) {
    if ($linea -match '^\s*SECRET_KEY\s*=') {
        $valor = ($linea -split '=', 2)[1].Trim().Trim("'", '"')
        $malas = @("", "cambiar", "cambia-esto-por-una-clave-aleatoria-de-50-caracteres",
                   "change-me", "changeme", "secret-key", "example-secret-key")
        if ($valor.Length -ge 32 -and ($malas -notcontains $valor.ToLower())) { $necesitaClave = $false }
    }
}
if ($necesitaClave) {
    $nueva = (& $venvPython -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())").Trim()
    if (-not $nueva) { Write-Err "No se pudo generar SECRET_KEY."; exit 1 }
    $lineas = @(Get-Content $envPath -Encoding UTF8 -ErrorAction SilentlyContinue)
    $puesta = $false; $salida = @()
    foreach ($linea in $lineas) {
        if ($linea -match '^\s*SECRET_KEY\s*=') { $salida += "SECRET_KEY=$nueva"; $puesta = $true } else { $salida += $linea }
    }
    if (-not $puesta) { $salida += "SECRET_KEY=$nueva" }
    [System.IO.File]::WriteAllText($envPath, (($salida -join [Environment]::NewLine) + [Environment]::NewLine), [System.Text.UTF8Encoding]::new($false))
    Write-Ok "SECRET_KEY fija generada y guardada en .env"
} else {
    Write-Ok "SECRET_KEY valida encontrada en .env"
}

# ---------- [4/6] BASE DE DATOS -----------------------------
Write-Section "[4/6] Preparando la base de datos local ..."
$sqlite = Join-Path $projectRoot "db.sqlite3"
if ($ResetDb -and (Test-Path $sqlite)) {
    $respaldo = Join-Path $projectRoot ("db.sqlite3.broken-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    Rename-Item $sqlite $respaldo
    Write-Warn "Base anterior apartada en: $(Split-Path -Leaf $respaldo)"
}

$envOfflinePrevio = $env:OFFLINE_MODE
$envCeladorPrevio = $env:DISABLE_CELADOR_AUTO
try {
    # En PowerShell, asignar "" a $env:DATABASE_URL elimina la variable y .env la recarga.
    # OFFLINE_MODE=1 garantiza que el paso local no toque Neon ni se quede colgado en red.
    $env:OFFLINE_MODE = "1"
    $env:DISABLE_CELADOR_AUTO = "1"

    Write-Host "[INFO] Verificando la configuracion de Django..." -ForegroundColor Gray
    & $venvPython manage.py check
    if ($LASTEXITCODE -ne 0) { Write-Err "La configuracion de Django no es valida."; exit 1 }
    Write-Ok "Configuracion correcta"

    Write-Host "[INFO] Aplicando migraciones locales (SQLite)..." -ForegroundColor Gray
    $salida = & $venvPython manage.py migrate --database=default --noinput 2>&1
    if ($LASTEXITCODE -ne 0) {
        $salida | Select-Object -Last 6 | ForEach-Object { Write-Host $_ -ForegroundColor Gray }
        if (($salida -join " ") -match "already exists") {
            Write-Warn "La base local quedo a medias entre dos versiones del esquema."
            Write-Warn "Solucion:  .\setup\setup_windows.ps1 -ResetDb"
            Write-Host "(No se borra nada: la base actual se aparta como db.sqlite3.broken-<fecha>)" -ForegroundColor Gray
        } else {
            Write-Err "Las migraciones de la base local fallaron."
        }
        $tieneRemota = ($contenido -match '^\s*DATABASE_URL=.+')
        if ($tieneRemota) {
            Write-Host "[INFO] Hay DATABASE_URL configurada: el proyecto usara la base compartida." -ForegroundColor Gray
        } elseif (Test-Path $sqlite) {
            Write-Warn "Ya existia una db.sqlite3: se conserva y el setup continua con ella."
        } else {
            Write-Err "No hay base utilizable. Revisa el error anterior o ejecuta con -ResetDb."
            exit 1
        }
    } else {
        Write-Ok "Base de datos local lista"
    }
} finally {
    if ($null -eq $envOfflinePrevio) { Remove-Item Env:OFFLINE_MODE -ErrorAction SilentlyContinue }
    else { $env:OFFLINE_MODE = $envOfflinePrevio }
    if ($null -eq $envCeladorPrevio) { Remove-Item Env:DISABLE_CELADOR_AUTO -ErrorAction SilentlyContinue }
    else { $env:DISABLE_CELADOR_AUTO = $envCeladorPrevio }
}

if ($contenido -match '^\s*DATABASE_URL=.+') {
    Write-Host "[INFO] DATABASE_URL definida: verificando migraciones remotas (Neon)..." -ForegroundColor Gray
    $env:DISABLE_CELADOR_AUTO = "1"
    & $venvPython manage.py migrate --database=remota --noinput --verbosity=1
    $remCode = $LASTEXITCODE
    if ($null -eq $envCeladorPrevio) { Remove-Item Env:DISABLE_CELADOR_AUTO -ErrorAction SilentlyContinue }
    else { $env:DISABLE_CELADOR_AUTO = $envCeladorPrevio }
    if ($remCode -eq 0) { Write-Ok "Base remota actualizada" } else { Write-Warn "No se pudo migrar la base remota; el trabajo local continua normal." }
}

# ---------- [5/6] DATOS DE PRUEBA ---------------------------
Write-Section "[5/6] Cargando datos de prueba ..."
if ($Seed) {
    $env:DATABASE_URL = ""
    & $venvPython manage.py poblar_todo
    if ($LASTEXITCODE -ne 0) { Write-Warn "No se pudieron cargar los datos de prueba." }
    Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
}

# ---------- [6/6] COMPLETAR ---------------------------------
Write-Section "[6/6] Configuracion y comandos finales ..."
Write-Host ""
Write-Host "================================================================" -ForegroundColor Cyan
Write-Host "Setup COMPLETO" -ForegroundColor Green
Write-Host "================================================================" -ForegroundColor Cyan
Write-Host "Para iniciar el servidor:" -ForegroundColor Blue
Write-Host "  `"$venvPython`" manage.py runserver" -ForegroundColor White
Write-Host "  Abre http://127.0.0.1:8000/ en el navegador" -ForegroundColor Gray
Write-Host "Para ejecutar las pruebas:" -ForegroundColor Blue
Write-Host "  `"$venvPython`" manage.py test" -ForegroundColor White
Write-Host ""
