<#
.SYNOPSIS
    一键新建或重置干净的 MySQL 8 售后数据库并导入表结构与模拟数据。
.EXAMPLE
    .\scripts\init_clean_db.ps1 -Database aftersales_clean -Recreate
#>
param(
    [string]$DbHost = "127.0.0.1",
    [int]$Port = 3307,
    [string]$Database = "aftersales",
    [string]$AdminUser = "root",
    [string]$AppUser = "aftersales",
    [switch]$Recreate
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$adminPwd = $env:AFTERSALES_MYSQL_ADMIN_PASSWORD
if (-not $adminPwd -and (Test-Path "$repoRoot\.local\mysql-admin-password.txt")) {
    $adminPwd = (Get-Content "$repoRoot\.local\mysql-admin-password.txt" -Raw).Trim()
}
if (-not $adminPwd) {
    throw "请设置环境变量 AFTERSALES_MYSQL_ADMIN_PASSWORD 或提供 .local/mysql-admin-password.txt"
}

$env:MYSQL_PWD = $adminPwd

if ($Recreate) {
    mysql --host=$DbHost --port=$Port --user=$AdminUser -e "DROP DATABASE IF EXISTS ``$Database``;"
}
mysql --host=$DbHost --port=$Port --user=$AdminUser -e "CREATE DATABASE IF NOT EXISTS ``$Database`` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
$appHosts = @(mysql --host=$DbHost --port=$Port --user=$AdminUser -N -B -e "SELECT host FROM mysql.user WHERE user='$AppUser';")
foreach ($h in $appHosts) {
    $trimmedHost = $h.Trim()
    if ($trimmedHost) {
        mysql --host=$DbHost --port=$Port --user=$AdminUser -e "GRANT SELECT, CREATE, INSERT, UPDATE ON ``$Database``.* TO '$AppUser'@'$trimmedHost';"
    }
}
mysql --host=$DbHost --port=$Port --user=$AdminUser -e "FLUSH PRIVILEGES;"

Get-Content "$repoRoot\scripts\init-db\01-schema.sql" -Raw -Encoding UTF8 | mysql --host=$DbHost --port=$Port --user=$AdminUser --default-character-set=utf8mb4 $Database
Get-Content "$repoRoot\scripts\init-db\02-seed-data.sql" -Raw -Encoding UTF8 | mysql --host=$DbHost --port=$Port --user=$AdminUser --default-character-set=utf8mb4 $Database

Write-Output "[OK] 数据库 '$Database' 初始化完成（表结构 + 相对时间模拟数据已导入）。"
