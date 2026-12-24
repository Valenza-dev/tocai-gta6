-- Tocaí: ponte de teclado para os apps do phone-kit (VODKA).
--
-- No VODKA o teclado é do próprio jogo (o vise-mnk fica em espera) e as teclas não chegam à
-- página do celular: as setas viram controles do jogo, que o phone-kit bloqueia com o app aberto.
-- Este script lê o teclado direto (vise.input) só enquanto um app do phone-kit está aberto e manda
-- as teclas ao web host no mesmo formato do plugin do phone-kit:
--   {t = "key", vk = 38, ch = ""}   -> o SDK da página move o foco, aperta (Enter), volta (Esc/Backspace)
--                                      e digita em campos de texto.
-- Segurar R (0,5 s) fecha o app e guarda o celular.
-- Modo de digitação: com um campo de texto ativo a página avisa ("tocai.typing", repetido a cada
-- 0,4 s) e as teclas de letra deixam de mexer o personagem. Fora do campo ele anda normalmente.
-- Ctrl+V no campo manda "tocai.paste" para a página, que pede o texto copiado ao player.
-- Se a página avisar que já recebe o teclado do plugin (evento "tocai.native_keys"), a ponte desliga
-- para não duplicar teclas (o segurar R continua).

local REPEAT_DELAY, REPEAT_EVERY = 0.35, 0.07
local HOLD_R = 0.5          -- segundos segurando R para guardar o celular
local VK_R = 0x52
-- ação "voltar" do jogo (GAME_MENU / SCRIPT_PAD / FRONTEND), a mesma lista do scripts/lib/ui_kit_game.luau
local BACK = { 0x308588E6, 0x22A3B800, 0x156F7119 }

-- Comandos do jogo desligados enquanto se digita (mesmos códigos de scripts/lib/ui_kit_game.luau).
local BLOCK_TYPING = {
	0xD9D0E1C0, 0x8FFC75D6, 0xCEFD9220, -- pular, correr, entrar no veículo
	0x07CE1E61, 0xF84FA74F, 0xB2F377E8, 0xE30CD707, -- atirar, mirar, soco, recarregar
	0xDE794E3E, 0xDB096B85, 0x06052D11, -- cobertura, agachar, mergulhar
	0x7DCA9C75, 0xB73BCA77, 0xF19BE385, 0xF6BB7378, 0x424BD2D2, -- falar, contexto, interagir
	0x9469BE68, 0xCEE12B50, 0xD0842EDF, 0xF78D7337, -- sacar arma, habilidade, trocar arma
	0x7F8D09B8, 0x9959A6F0, 0xF8982F00, 0xF63A17F9, 0x26A18F47, 0x09A92B8B, -- câmera, trava de mira
	0x972F8D1E, 0x0F39B3D4, 0x580C4473, 0xAC4BD4F1, -- troca de personagem, radar, HUD, roda de armas
	0xFEFAB9B4, 0x63A0D258, 0x65D24C98, 0xF1301666, 0x22E0F7E7, 0x9785CE13, 0x889A626F, -- sair do carro, buzina, freio de mão, farol, rádio, arma do carro
}
-- V abre o mapa (botão View): todos os comandos ligados a mapa, radar e menu de pausa. Os nomes foram
-- conferidos na tabela de comandos do game_scarlett_master.exe 1.0.2.1.
local BLOCK_MAP = {
	"INPUT_MAP", "INPUT_FRONTEND_SELECT", "INPUT_GAME_MENU_SELECT", "INPUT_SCRIPT_SELECT", "INPUT_PLAYER_MENU",
	"INPUT_MULTIPLAYER_INFO", "INPUT_REVEAL_HUD", "INPUT_EXPAND_RADAR", "INPUT_REGULAR_RADAR", "INPUT_SIMPLE_RADAR",
	"INPUT_FRONTEND_PAUSE", "INPUT_FRONTEND_PAUSE_ALTERNATE", "INPUT_GAME_MENU_OPTION",
}
for _, n in BLOCK_MAP do table.insert(BLOCK_TYPING, vise.joaat(n)) end
-- só a pé: andar (MOVE_LR/UD) e olhar (LOOK_LR/UD, teclas I/J/K/L). Dirigindo, volante, acelerador e câmera ficam livres.
local BLOCK_ON_FOOT = { 0x4D8FB4C1, 0xFDA83190, vise.joaat("INPUT_LOOK_LR"), vise.joaat("INPUT_LOOK_UD") }
local TYPING_TTL = 1.2      -- sem aviso da página por este tempo, solta o personagem sozinho
local TYPING_TAIL = 0.2     -- a tecla que encerra a digitação não vira comando do jogo
local typing_until = 0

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
	[0xBF] = { "/", "?" }, [0xC1] = { "/", "?" }, [0x6F] = { "/", "/" }, [0xBB] = { "=", "+" }, -- links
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
		typing_until = 0
		table.clear(held)
	end
end)

vise.events.on("phone_kit.app", function(msg)
	if type(msg) == "table" and msg.name == "tocai.typing" then
		local t = vise.time.clock()
		if msg.v == true and open_app then
			typing_until = t + TYPING_TTL
		else
			typing_until = math.min(typing_until, t + TYPING_TAIL)
		end
	end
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

-- Desliga os comandos por um frame (precisa repetir a cada frame; parou de chamar, tudo volta).
local function block_controls()
	for _, h in BLOCK_TYPING do
		pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", 0, h, false)
	end
	local okp, ped = pcall(vise.native.call, "PLAYER::PLAYER_PED_ID", "->h")
	if okp and ped then
		local okv, in_car = pcall(vise.native.call, "PED::IS_PED_IN_ANY_VEHICLE", "h,b->b", ped, false)
		if okv and in_car == true then return end
	end
	for _, h in BLOCK_ON_FOOT do
		pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", 0, h, false)
	end
end

vise.on_tick(function()
	local t = vise.time.clock()

	step_put_away(t)

	if not open_app then return end
	local typing = t < typing_until
	if typing then block_controls() end

	-- segurar R = sair do celular (vale mesmo com o teclado nativo do phone-kit)
	-- (digitando, R é só uma letra)
	if typing then
		if r_since and not r_fired then hold_ui(0, t, true) end
		r_since, r_fired = nil, vise.input.is_key_down(VK_R)
	elseif vise.input.is_key_down(VK_R) then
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
		if edge(vk, t) then
			if not ctrl then
				send(vk, if shift then ch[2] else ch[1])
			elseif vk == 0x56 and vise.input.is_key_down(0x11) and not vise.input.is_key_down(0x12) then
				vise.events.emit("phone_kit.to_page", { name = "tocai.paste", v = true })
			end
		end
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
