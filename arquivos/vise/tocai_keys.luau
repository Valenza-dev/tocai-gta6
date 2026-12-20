-- Tocaí: ponte de teclado para os apps do phone-kit (VODKA).
--
-- No VODKA o teclado é do próprio jogo (o vise-mnk fica em espera) e as teclas não chegam à
-- página do celular: as setas viram controles do jogo, que o phone-kit bloqueia com o app aberto.
-- Este script lê o teclado direto (vise.input) só enquanto um app do phone-kit está aberto e manda
-- as teclas ao web host no mesmo formato do plugin do phone-kit:
--   {t = "key", vk = 38, ch = ""}   -> o SDK da página move o foco, aperta (Enter), volta (Esc/Backspace)
--                                      e digita em campos de texto.
-- Segurar R (0,5 s) fecha o app e guarda o celular.
-- Se a página avisar que já recebe o teclado do plugin (evento "tocai.native_keys"), a ponte desliga
-- para não duplicar teclas (o segurar R continua).

local REPEAT_DELAY, REPEAT_EVERY = 0.35, 0.07
local HOLD_R = 0.5          -- segundos segurando R para guardar o celular
local VK_R = 0x52
-- ação "voltar" do jogo (GAME_MENU / SCRIPT_PAD / FRONTEND), a mesma lista do scripts/lib/ui_kit_game.luau
local BACK = { 0x308588E6, 0x22A3B800, 0x156F7119 }

local open_app: string? = nil
local native = false
local held: { [number]: number } = {} -- vk -> hora da próxima repetição
local was: { [number]: boolean } = {}
local r_since: number? = nil  -- desde quando R está apertado
local r_fired = false
-- guardar o celular depois de fechar o app: espera o phone-kit devolver a tela do celular (ele
-- bloqueia o "voltar" do jogo enquanto fecha) e então aperta o "voltar" algumas vezes até o celular sumir
local put_away: { at: number, frame: number, tries: number }? = nil

-- teclas de navegação (repetem segurando: setas e Backspace)
local NAV = { 37, 38, 39, 40, 13, 8, 27 }
local REPEATS = { [37] = true, [38] = true, [39] = true, [40] = true, [8] = true }

-- teclas que digitam: vk -> {normal, com shift}
local TYPE: { [number]: { string } } = {
	[0x20] = { " ", " " },
	[0xBD] = { "-", "_" }, [0xBE] = { ".", ">" }, [0xBC] = { ",", "<" },
	[0xDE] = { "'", "\"" }, [0x6D] = { "-", "-" }, [0x6E] = { ".", "." },
}
do
	local lower, upper = "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
	for i = 1, 26 do
		TYPE[0x40 + i] = { string.sub(lower, i, i), string.sub(upper, i, i) }
	end
	local digits, shifted = "0123456789", ")!@#$%\"&*("
	for i = 0, 9 do
		local d = string.sub(digits, i + 1, i + 1)
		TYPE[0x30 + i] = { d, string.sub(shifted, i + 1, i + 1) }
		TYPE[0x60 + i] = { d, d } -- teclado numérico
	end
end

local function send(vk: number, ch: string)
	vise.events.emit("phone_kit.to_host", { t = "key", vk = vk, ch = ch, src = "tocai" })
end

local function reset_keys()
	for vk in TYPE do was[vk] = vise.input.is_key_down(vk) end
	for _, vk in NAV do was[vk] = vise.input.is_key_down(vk) end
	table.clear(held)
	r_since, r_fired = nil, vise.input.is_key_down(VK_R)
end

vise.events.on("phone_kit.to_host", function(msg)
	if type(msg) ~= "table" then return end
	if msg.t == "open" and type(msg.app) == "string" then
		open_app = msg.app
		reset_keys() -- não repassa a tecla que abriu o app
	elseif msg.t == "close" then
		open_app = nil
		table.clear(held)
	end
end)

vise.events.on("phone_kit.app", function(msg)
	if type(msg) == "table" and msg.name == "tocai.native_keys" then
		if not native then vise.log("[tocai] teclado do phone-kit ativo; ponte de teclado desligada") end
		native = true
	end
end)

-- Borda de subida: o detector do VISE (pega toques rápidos entre dois ticks) ou a nossa leitura.
local function edge(vk: number, t: number): boolean
	local down = vise.input.is_key_down(vk)
	local before = was[vk]
	was[vk] = down
	local ok, jp = pcall(vise.input.just_pressed, vk)
	if (ok and jp == true) or (down and not before) then
		if REPEATS[vk] then held[vk] = t + REPEAT_DELAY end
		return true
	end
	if down and REPEATS[vk] and held[vk] and t >= held[vk] then
		held[vk] = t + REPEAT_EVERY
		return true
	end
	if not down then held[vk] = nil end
	return false
end

-- Anel de progresso no app enquanto R está apertado (~25 atualizações por segundo).
local hold_sent = 0
local function hold_ui(v: number, t: number, force: boolean)
	if not force and t - hold_sent < 0.04 then return end
	hold_sent = t
	vise.events.emit("phone_kit.to_page", { name = "tocai.hold", v = v })
end

-- Fecha o app (como o B do phone-kit) e depois guarda o celular.
local function put_phone_away(t: number)
	vise.log("[tocai] R segurado: fechando o app e guardando o celular")
	vise.events.emit("phone_kit.host", { t = "exit" }) -- o runtime do phone-kit fecha o app
	open_app = nil
	table.clear(held)
	put_away = { at = t + 1.1, frame = 0, tries = 0 }
end

local function step_put_away(t: number)
	local p = put_away
	if not p or t < p.at then return end
	local ok, still = pcall(vise.gameui.phone.is_open)
	if ok and not still then put_away = nil return end
	-- 3 frames apertado, 6 soltos; no máximo 4 tentativas
	if p.frame < 3 then
		for _, h in BACK do
			pcall(vise.native.call, "PAD::SET_CONTROL_VALUE_NEXT_FRAME", "i32,u32,f32->b", 0, h, 1.0)
		end
	end
	p.frame += 1
	if p.frame >= 9 then
		p.frame = 0
		p.tries += 1
		if p.tries >= 4 then
			put_away = nil
			vise.log("[tocai] o celular continuou aberto; aperte R ou Backspace uma vez para guardar")
		end
	end
end

vise.on_tick(function()
	local t = vise.time.clock()

	step_put_away(t)

	if not open_app then return end

	-- segurar R = sair do celular (vale mesmo com o teclado nativo do phone-kit)
	if vise.input.is_key_down(VK_R) then
		if not r_fired then
			r_since = r_since or t
			local prog = (t - (r_since :: number)) / HOLD_R
			if prog >= 1 then
				r_fired = true
				hold_ui(1, t, true)
				put_phone_away(t)
				return
			end
			hold_ui(prog, t, false)
		end
	else
		if r_since and not r_fired then hold_ui(0, t, true) end
		r_since, r_fired = nil, false
	end

	-- TAB / Shift+TAB = próxima / aba anterior (vale mesmo com o teclado nativo do phone-kit)
	if edge(0x09, t) then
		vise.events.emit("phone_kit.to_page", { name = "tocai.tab", v = if vise.input.is_key_down(0x10) then -1 else 1 })
	end

	if native then return end
	for _, vk in NAV do
		if edge(vk, t) then send(vk, "") end
	end
	local shift = vise.input.is_key_down(0x10)
	local ctrl = vise.input.is_key_down(0x11) or vise.input.is_key_down(0x12)
	for vk, ch in TYPE do
		if edge(vk, t) and not ctrl then send(vk, if shift then ch[2] else ch[1]) end
	end
end)

-- ---- mundo -> player (VODKA/scripts/.data/tocai_keys.json, lido pelo tocai_daemon.py) ----------
-- personagem atual (modelo do jogador) e jogo fechando.
local world = { char = 0, bye = false }
local world_check = 0
local CHAR_STABLE = 3.0
local cand_model, cand_since = 0, 0
local function world_save()
	vise.storage.set("world", { char = world.char, bye = world.bye, at = vise.time.clock() })
end

vise.on_tick(function()
	local t = vise.time.clock()
	if t < world_check then return end
	world_check = t + 0.25
	local changed = false
	local okp, ped = pcall(vise.native.call, "PLAYER::PLAYER_PED_ID", "->h")
	if okp and ped then
		local okm, model = pcall(vise.native.call, "ENTITY::GET_ENTITY_MODEL", "h->u32", ped)
		-- só vale depois de 3 s estável: na tela de carregamento o jogo usa um modelo provisório
		if okm and type(model) == "number" and model ~= 0 and model ~= world.char then
			if model ~= cand_model then
				cand_model, cand_since = model, t
			elseif t - cand_since >= CHAR_STABLE then
				world.char = model
				changed = true
				vise.log(string.format("[tocai] personagem: modelo 0x%08X", model))
			end
		else
			cand_model = 0
		end
	end
	if world.bye then world.bye, changed = false, true end
	if changed then world_save() end
end)

vise.on_unload(function(reason)
	if reason == "shutdown" then
		world.bye = true
		pcall(world_save)
	end
end)

vise.log("[tocai] ponte de teclado pronta (setas, Enter, Esc/Backspace, digitação; segure R para guardar o celular)")
