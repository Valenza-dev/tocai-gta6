/*
 * tocai-launcher.asi - liga o player do Tocai sozinho quando o GTA VI abre.
 *
 * O VISE (ou o carregador de mods do VODKA) carrega este .asi junto com o jogo.
 * Ele procura VODKA\mods\tocai\daemon\tocai_daemon.py e inicia o player em segundo
 * plano com --watch-game (o player fecha sozinho quando o jogo fecha).
 * Se o player ja estiver rodando (modo automatico do Windows, por exemplo), nao faz nada.
 * Registro do que aconteceu: VODKA\mods\tocai\launcher.log
 *
 * Compilar: launcher\build.bat (MSVC x64).
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

static HMODULE g_self;
static wchar_t g_log[MAX_PATH * 2];

static void tlog(const wchar_t *fmt, ...)
{
    FILE *f;
    SYSTEMTIME t;
    va_list ap;
    if (!g_log[0] || _wfopen_s(&f, g_log, L"a, ccs=UTF-8") != 0 || !f) return;
    GetLocalTime(&t);
    fwprintf(f, L"%04d-%02d-%02d %02d:%02d:%02d ", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond);
    va_start(ap, fmt);
    vfwprintf(f, fmt, ap);
    va_end(ap);
    fputwc(L'\n', f);
    fclose(f);
}

static BOOL exists(const wchar_t *p)
{
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static void parent(wchar_t *p) /* corta o ultimo "\algo" */
{
    wchar_t *s = wcsrchr(p, L'\\');
    if (s) *s = 0;
}

/* Acha o pythonw.exe: mods\tocai\python\ (Python embutido), depois o Python instalado no usuario,
   depois o PATH e por ultimo o launcher pyw.exe do Windows. */
static BOOL find_pythonw(const wchar_t *tocai, wchar_t *out, size_t n, BOOL *is_pyw)
{
    wchar_t buf[MAX_PATH * 2], la[MAX_PATH];
    WIN32_FIND_DATAW fd;
    HANDLE h;
    int best = -1;
    *is_pyw = FALSE;

    swprintf(buf, MAX_PATH * 2, L"%s\\python\\pythonw.exe", tocai);
    if (exists(buf)) { wcsncpy_s(out, n, buf, _TRUNCATE); return TRUE; }

    if (GetEnvironmentVariableW(L"LOCALAPPDATA", la, MAX_PATH)) {
        swprintf(buf, MAX_PATH * 2, L"%s\\Programs\\Python\\Python3*", la);
        h = FindFirstFileW(buf, &fd);
        if (h != INVALID_HANDLE_VALUE) {
            do {
                int v = _wtoi(fd.cFileName + 7); /* "Python312" -> 312 */
                wchar_t c[MAX_PATH * 2];
                swprintf(c, MAX_PATH * 2, L"%s\\Programs\\Python\\%s\\pythonw.exe", la, fd.cFileName);
                if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && v > best && exists(c)) {
                    best = v;
                    wcsncpy_s(out, n, c, _TRUNCATE);
                }
            } while (FindNextFileW(h, &fd));
            FindClose(h);
        }
        if (best >= 0) return TRUE;
    }

    if (SearchPathW(NULL, L"pythonw.exe", NULL, (DWORD)n, out, NULL)) return TRUE;
    if (SearchPathW(NULL, L"pyw.exe", NULL, (DWORD)n, out, NULL)) { *is_pyw = TRUE; return TRUE; }
    return FALSE;
}

static DWORD WINAPI worker(LPVOID unused)
{
    wchar_t vodka[MAX_PATH * 2], tocai[MAX_PATH * 2], daemon_dir[MAX_PATH * 2], script[MAX_PATH * 2];
    wchar_t py[MAX_PATH * 2], cmd[MAX_PATH * 6], mutex_name[128];
    BOOL is_pyw;
    HANDLE m;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    (void)unused;

    /* ...\VODKA\plugins\tocai-launcher.asi  ou  ...\VODKA\mods\tocai-launcher.asi */
    GetModuleFileNameW(g_self, vodka, MAX_PATH * 2);
    parent(vodka);
    parent(vodka);
    swprintf(tocai, MAX_PATH * 2, L"%s\\mods\\tocai", vodka);
    swprintf(script, MAX_PATH * 2, L"%s\\daemon\\tocai_daemon.py", tocai);
    if (!exists(script)) return 0; /* Tocai nao instalado: fica quieto */
    swprintf(g_log, MAX_PATH * 2, L"%s\\launcher.log", tocai);
    swprintf(daemon_dir, MAX_PATH * 2, L"%s\\daemon", tocai);

    if (!GetEnvironmentVariableW(L"TOCAI_MUTEX", mutex_name, 128))
        wcscpy_s(mutex_name, 128, L"Local\\TocaiPhoneKitDaemon");
    if (!find_pythonw(tocai, py, MAX_PATH * 2, &is_pyw)) {
        tlog(L"ERRO: Python nao encontrado. Instale o Python 3 (rode \"Tocai - Instalar requisitos.bat\").");
        return 0;
    }
    swprintf(cmd, MAX_PATH * 6, L"\"%s\" %s\"%s\" --watch-game", py, is_pyw ? L"-3 " : L"", script);

    /* Vigia: enquanto o jogo estiver aberto, confere a cada 5 s se o player esta vivo (o mutex dele existe)
       e liga de novo se ele caiu. No maximo 10 vezes, com 20 s entre tentativas, para nao ficar em loop. */
    {
        int starts = 0, misses = 0;
        DWORD last = 0;
        for (;;) {
            m = OpenMutexW(SYNCHRONIZE, FALSE, mutex_name);
            if (m) {
                CloseHandle(m);
                if (starts == 0 && last == 0) {
                    tlog(L"jogo aberto (pid %lu): o player ja estava rodando", GetCurrentProcessId());
                    last = GetTickCount();
                }
                misses = 0;
            } else if (++misses >= 2 && (last == 0 || GetTickCount() - last > 20000)) {
                /* 2 checagens seguidas sem o player (evita pegar o meio de uma troca) */
                if (starts >= 10) {
                    tlog(L"ERRO: o player caiu 10 vezes; parei de religar. Veja mods\\tocai\\daemon.log");
                    return 0;
                }
                ZeroMemory(&si, sizeof si);
                si.cb = sizeof si;
                si.dwFlags = STARTF_USESHOWWINDOW;
                si.wShowWindow = SW_HIDE;
                ZeroMemory(&pi, sizeof pi);
                if (CreateProcessW(NULL, cmd, NULL, NULL, FALSE,
                                   CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB | CREATE_NEW_PROCESS_GROUP,
                                   NULL, daemon_dir, &si, &pi) ||
                    /* sem permissao de sair do "job" do jogo: tenta sem essa flag */
                    CreateProcessW(NULL, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                                   NULL, daemon_dir, &si, &pi)) {
                    tlog(starts == 0 ? L"jogo aberto (pid %lu): player iniciado (pid %lu) com %s"
                                     : L"player tinha caido (jogo pid %lu): religado (pid %lu) com %s",
                         GetCurrentProcessId(), pi.dwProcessId, py);
                    CloseHandle(pi.hThread);
                    CloseHandle(pi.hProcess);
                } else {
                    tlog(L"ERRO ao iniciar o player (codigo %lu): %s", GetLastError(), cmd);
                }
                starts++;
                last = GetTickCount();
                misses = 0;
            }
            Sleep(starts == 0 && last == 0 ? 0 : 5000);
            if (starts == 0 && last == 0) misses = 2; /* primeira vez: liga na hora */
        }
    }
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID r)
{
    (void)r;
    if (reason == DLL_PROCESS_ATTACH) {
        HANDLE t;
        g_self = h;
        DisableThreadLibraryCalls(h);
        t = CreateThread(NULL, 0, worker, NULL, 0, NULL);
        if (t) CloseHandle(t);
    }
    return TRUE;
}
