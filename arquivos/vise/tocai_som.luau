-- Tocaí: som realista, "Bluetooth" do carro, atalhos e widget (VODKA / VISE).
--
-- Este script não toca som: ele descreve a cena para o player (tocai_daemon.py), que aplica o
-- efeito na música (volume pela distância, lado esquerdo/direito, abafado, timbre de celular ou de carro).
--   * A pé: o som sai do celular do personagem e fica mais baixo com a câmera longe.
--   * Bluetooth: o celular só pareia DENTRO do carro (motor ligado). Saindo do carro com música tocando,
--     e o motor ligado, ela continua nas caixas dele (abafada; porta/vidro aberto = mais clara) até você se afastar ~30 m,
--     desparear pelo app, o motor desligar ou o carro ser destruído. Quem decide é o MOTOR: saiu e deixou
--     ligado, continua conectado (mesmo com a música parada); motor desligado, a música vai para o celular.
--   * Um carro, uma música: se o carro está pareado com o celular do outro personagem (tocando),
--     a sua música espera; desconecte pelo app (Som > Desconectar) para o seu celular parear.
--     Se o rádio do jogo estiver ligado numa estação, o Tocaí dá a vez (pausa). Escolha a estação
--     "Tocaí BT" (ou desligue o rádio) e aperte F6 uma vez: ele aprende qual é a estação dele.
--   * O outro personagem: se ele ficou com música tocando e está perto, você ouve de onde ele está.
--   * Ambiente: lugar fechado (eco), debaixo d'água (abafado), falas e cenas (a música abaixa).
--   * Fones de ouvido (app > Som): o personagem põe fones, a música soa no volume do carro, sem 3D,
--     e o celular não pareia com carro. Cada personagem tem o seu (o outro ouve só um vazamento de perto).
-- Atalhos (com o celular guardado): F5 música anterior, F6 tocar/pausar, F7 próxima, F8 vidros do carro.
-- Canal com o player: vise.storage -> VODKA/scripts/.data/tocai_som.json (o player lê).
-- O player responde gerando scripts/tocai_np.luau (o VISE recarrega sozinho), que emite "tocai.np".

local N = vise.native
local ROT_ORDER = 2
local SCENE_EVERY = 0.1
local BT_RANGE = 30          -- metros: além disso o carro "desconecta"
local ENGINE_SETTLE = 0.8    -- segundos com o motor desligado até desconectar (ignora oscilação ao sair)
local OTHER_RANGE = 45       -- metros: além disso não se ouve o outro personagem
local WIDGET_SECS = 4.0
local KEYS = { [0x74] = "prev", [0x75] = "toggle", [0x76] = "next", [0x77] = "windows" } -- F5, F6, F7, F8
local DUCK_HOLD = 1.2        -- segundos: a música continua baixa um pouco depois da fala
local SWITCH_GRACE = 8.0     -- segundos: logo após trocar de personagem, a música do anterior conta como tocando
-- personagens conhecidos trocam rápido; outros modelos (tela de carregamento) esperam 3 s
local KNOWN_CHARS = { [0x3F959856] = true, [0x1545B75D] = true }

local function call(name: string, sig: string, ...)
	return pcall(N.call, name, sig, ...)
end

-- ---- estado ----------------------------------------------------------------------------------
local app_open = false
local player_char = 0
local player_ped: any = nil
local stable_ped: any = nil       -- ped do personagem atual (depois de estável)
local cand_model, cand_since = 0, 0
local other = { ped = nil :: any, char = 0 }
local pair: { [number]: any } = {} -- personagem (modelo) -> carro pareado com o celular dele
local block_veh: any = nil         -- carro desconectado pelo app: não pareia de novo até sair dele
local allow_veh: any = nil         -- pareamento automático desligado: "Conectar ao carro" libera este carro
local game_ms, game_ms_at = -1, 0  -- relógio do jogo: parado = jogo pausado (ESC, menu)
local paused = false
local fade_since: number? = nil    -- tela preta / carregamento desde quando
local reload_done = false
local hb_at = 0
local cur_veh: any = nil
local windows: { [string]: boolean } = {} -- vidros abaixados com F8 (o jogo não informa)
local bt_off_seen: number? = nil
local bt_on_seen: number? = nil
local duck_until = 0
local other_grace_until = 0        -- troca de personagem: até aqui a música do anterior conta como tocando
local other_was_playing = false
local bt_idx: number? = vise.storage.get("bt_idx") -- índice da estação "Tocaí BT" (aprendido com F6)
local force_idx: number? = nil      -- F6 com o rádio ligado: toca mesmo assim até trocar de estação
local last_idx: number? = nil
local in_car_prev = false
local mode_prev = ""
local scene_at = 0
local scene_next = 0
local last_err = ""
local last_written = ""
local key_seq = vise.storage.get("key_seq") or 0
local was_down: { [number]: boolean } = {}

-- widget
local np: { [string]: any } = { title = "", author = "", playing = false, status = "idle", art = "", seq = -1, bg = "", fones = false, fb = "", auto = true }
local widget_until = 0
local widget_note = ""

vise.events.on("phone_kit.to_host", function(msg)
	if type(msg) ~= "table" then return end
	if msg.t == "open" then app_open = true elseif msg.t == "close" then app_open = false end
end)

local function show_widget(note: string?)
	widget_note = note or ""
	widget_until = vise.time.clock() + WIDGET_SECS
end

local function hex(c: number): string return string.format("%08x", c % 0x100000000) end

-- o outro personagem está com música tocando (o player informa em np.bg)? Logo depois da troca o
-- player ainda não respondeu: vale o que o personagem anterior tocava (senão o carro dele seria "roubado").
local function other_playing(): boolean
	if other.char == 0 then return false end
	if type(np.bg) == "string" and string.find(np.bg, hex(other.char), 1, true) ~= nil then return true end
	return other_was_playing and vise.time.clock() < other_grace_until
end

-- o outro personagem está de fones (np.fb)?
local function other_fones(): boolean
	return other.char ~= 0 and type(np.fb) == "string" and string.find(np.fb, hex(other.char), 1, true) ~= nil
end

-- desconectar pelo app (Som > Desconectar do carro)
local function bt_off_request()
	if cur_veh and other.char ~= 0 and pair[other.char] == cur_veh then
		pair[other.char] = nil
		show_widget("Carro desconectado do outro celular - pareando o seu")
	elseif pair[player_char] then
		if cur_veh and pair[player_char] == cur_veh then block_veh = cur_veh end
		pair[player_char] = nil
		show_widget("Bluetooth desconectado - tocando no celular")
	else
		show_widget("Nenhum carro conectado")
	end
end

-- conectar de novo pelo app (depois de desconectar na mão)
local function bt_on_request()
	if not cur_veh then show_widget("Entre num carro para conectar") return end
	block_veh = nil
	allow_veh = cur_veh
	if other.char ~= 0 and pair[other.char] == cur_veh then pair[other.char] = nil end
	show_widget("Conectando ao carro...")
end

vise.events.on("tocai.np", function(v)
	if type(v) ~= "table" then return end
	if type(v.bt_on) == "number" then
		if bt_on_seen ~= nil and v.bt_on ~= bt_on_seen then bt_on_request() end
		bt_on_seen = v.bt_on
	end
	if type(v.bt_off) == "number" then
		if bt_off_seen ~= nil and v.bt_off ~= bt_off_seen then bt_off_request() end
		bt_off_seen = v.bt_off
	end
	local changed = v.title ~= np.title or v.playing ~= np.playing
	for k, x in v do np[k] = x end
	if changed and np.title ~= "" then
		widget_note = ""
		widget_until = vise.time.clock() + WIDGET_SECS
	end
end)

-- ---- geometria -------------------------------------------------------------------------------
local cam = { x = 0, y = 0, z = 0, fx = 0, fy = 1, ok = false }

local function read_cam()
	-- no 1.0.2.1 as rotações de câmera vêm em radianos (validador do VISE); o FINAL_RENDERED é reserva
	local ok, x, y, z = call("CAMERA::GET_GAMEPLAY_CAM_COORD", "->v3")
	if not ok or type(x) ~= "number" then ok, x, y, z = call("CAMERA::GET_FINAL_RENDERED_CAM_COORD", "->v3") end
	local okr, _rx, _ry, rz = call("CAMERA::GET_GAMEPLAY_CAM_ROT", "i32->v3", ROT_ORDER)
	if not okr or type(rz) ~= "number" then
		okr, _rx, _ry, rz = call("CAMERA::GET_FINAL_RENDERED_CAM_ROT", "i32->v3", ROT_ORDER)
	end
	cam.ok = ok and okr and type(x) == "number" and type(rz) == "number"
	if not cam.ok then return end
	cam.x, cam.y, cam.z = x, y, z
	cam.fx, cam.fy = -math.sin(rz), math.cos(rz)
end

local function valid(e): boolean
	if e == nil or not N.handle_valid(e) then return false end
	local ok, ex = call("ENTITY::DOES_ENTITY_EXIST", "h->b", e)
	return ok and ex == true
end

local function coords(e): (number?, number?, number?)
	local ok, x, y, z = call("ENTITY::GET_ENTITY_COORDS", "h,b->v3", e, true)
	if ok and type(x) == "number" then return x, y, z end
	return nil, nil, nil
end

-- distância até a câmera, lado (-1 esquerda .. 1 direita) e "atrás" (0..1)
local function rel(x: number, y: number, z: number): (number, number, number)
	local dx, dy, dz = x - cam.x, y - cam.y, z - cam.z
	local d = math.sqrt(dx * dx + dy * dy + dz * dz)
	local h = math.sqrt(dx * dx + dy * dy)
	if h < 0.05 then return d, 0, 0 end
	local rx, ry = cam.fy, -cam.fx -- vetor "direita" da câmera
	local pan = math.clamp((dx * rx + dy * ry) / h, -1, 1)
	local behind = math.clamp(-(dx * cam.fx + dy * cam.fy) / h, 0, 1)
	return d, pan, behind
end

local function r1(v: number): number return math.floor(v * 10 + 0.5) / 10 end
local function r2(v: number): number return math.floor(v * 20 + 0.5) / 20 end

-- ---- carro: aberto? ligado? destruído? -------------------------------------------------------------
local function vkey(v): string return tostring(v) end

local function openness(v): number
	-- 0 = fechado, 1 = aberto (porta escancarada, capota abaixada)
	local o = 0
	for door = 0, 5 do
		local ok, r = call("VEHICLE::GET_VEHICLE_DOOR_ANGLE_RATIO", "h,i32->f32", v, door)
		if ok and type(r) == "number" and r > 0.05 then o = math.max(o, math.clamp(r * 1.2, 0, 1)) end
	end
	local okc, conv = call("VEHICLE::IS_VEHICLE_A_CONVERTIBLE", "h,b->b", v, false)
	if okc and conv == true then
		local okr, st = call("VEHICLE::GET_CONVERTIBLE_ROOF_STATE", "h->i32", v)
		if okr and (st == 1 or st == 2) then o = math.max(o, 0.9) end
	end
	if windows[vkey(v)] then o = math.max(o, 0.6) end
	local broken = 0
	for w = 0, 3 do
		local okw, intact = call("VEHICLE::IS_VEHICLE_WINDOW_INTACT", "h,i32->b", v, w)
		if okw and intact == false then broken += 1 end
	end
	return math.max(o, math.min(0.6, broken * 0.2))
end

local function dead_car(v): boolean
	local ok, dead = call("ENTITY::IS_ENTITY_DEAD", "h->b", v)
	if ok and dead == true then return true end
	local okd, drv = call("VEHICLE::IS_VEHICLE_DRIVEABLE", "h,b->b", v, false)
	return okd and drv == false
end

local function engine_on(v): boolean
	local ok, on = call("VEHICLE::GET_IS_VEHICLE_ENGINE_RUNNING", "h->b", v)
	if not ok or type(on) ~= "boolean" then return true end -- sem resposta: considera ligado
	return on
end

-- há quanto tempo o motor deste carro está desligado (0 = ligado)
local off_veh: any, off_since = nil, 0
local function engine_off_for(v, t: number): number
	if engine_on(v) then off_veh = nil return 0 end
	if off_veh ~= v then off_veh, off_since = v, t end
	return math.max(t - off_since, 0.001) -- nunca 0: 0 quer dizer ligado
end

local function dist3(ax: number, ay: number, az: number, bx: number, by: number, bz: number): number
	return math.sqrt((ax - bx) ^ 2 + (ay - by) ^ 2 + (az - bz) ^ 2)
end

-- ---- ambiente -------------------------------------------------------------------------------------
local function env(ped, t: number): (number, number, number)
	local okw, uw = call("PED::IS_PED_SWIMMING_UNDER_WATER", "h->b", ped)
	local okn, int = call("INTERIOR::GET_INTERIOR_FROM_ENTITY", "h->i32", ped)
	local talking = false
	local ok1, conv = call("AUDIO::IS_SCRIPTED_CONVERSATION_ONGOING", "->b")
	if ok1 and conv == true then talking = true end
	if not talking then
		local ok2, sp = call("AUDIO::IS_ANY_SPEECH_PLAYING", "h->b", ped)
		if ok2 and sp == true then talking = true end
	end
	if not talking then
		local ok3, cut = call("ANIMSCENE::_IS_CUTSCENE_PLAYING", "->b")
		if ok3 and cut == true then talking = true end
	end
	if talking then duck_until = t + DUCK_HOLD end
	return (if okw and uw == true then 1 else 0), (if okn and type(int) == "number" and int ~= 0 then 1 else 0),
		(if t < duck_until then 1 else 0)
end

-- ---- fones de ouvido no personagem -----------------------------------------------------------------
-- Experimental: usa o primeiro modelo de fone que o jogo conhecer; sem nenhum, só o som muda.
local BodyProp: any = nil
local fones_prop: any = nil
do
	local ok, mod = pcall(require, "body_prop")
	if ok then BodyProp = mod else vise.log("[tocai] fones: body_prop indisponível (" .. tostring(mod) .. ")") end
end

local function fones_tick(dt: number, want: boolean)
	if not BodyProp then return end
	if not fones_prop then
		if not want then return end
		local ok, p = pcall(BodyProp.new, {
			models = { "prop_headphones_01", "prop_headphones_01a", "prop_cs_headphones", "prop_headset_01",
				"ba_prop_battle_headphones_01", "h4_prop_h4_headphones_01a", "prop_earbuds_01" },
			side = 0, forward = 0.01, height = 0.66, -- na altura das orelhas (origem do ped = quadril)
			place_key = "tocai_fones_place", storage_key = "tocai_fones_fit", looks = 3,
			log = function(m) vise.log("[tocai] fones: " .. m) end,
			on_worn = function(m) vise.log("[tocai] fones colocados (" .. m .. ")") end,
		})
		if not ok then
			vise.log("[tocai] fones: " .. tostring(p))
			BodyProp = nil
			return
		end
		fones_prop = p
	end
	local ok, err = pcall(fones_prop.update, fones_prop, dt, want)
	if not ok then
		vise.log("[tocai] fones: " .. tostring(err))
		pcall(fones_prop.remove, fones_prop, "erro")
		fones_prop, BodyProp = nil, nil
	end
end

-- ---- cena (10x por segundo) ------------------------------------------------------------------
local function scene(t: number)
	local okp, ped = call("PLAYER::PLAYER_PED_ID", "->h")
	if not okp or not valid(ped) then return end
	local okm, model = call("ENTITY::GET_ENTITY_MODEL", "h->u32", ped)
	if okm and type(model) == "number" and model ~= 0 and model ~= player_char then
		-- trocou de personagem (estável por 3 s: o jogo usa um modelo provisório no carregamento):
		-- o anterior vira "o outro" (se ainda existir no mundo); o pareamento de cada um continua dele
		if model ~= cand_model then
			cand_model, cand_since = model, t
		elseif t - cand_since >= (if KNOWN_CHARS[model] and player_char ~= 0 then 0.6 else 3.0) then
			if player_char ~= 0 and stable_ped then
				other.ped, other.char = stable_ped, player_char
				-- o player pode levar ~1-3 s para contar que o anterior continua tocando (np.bg)
				other_was_playing = np.playing == true or string.find(tostring(np.bg), hex(player_char), 1, true) ~= nil
				other_grace_until = t + SWITCH_GRACE
			end
			player_char = model
			block_veh = nil
			stable_ped = ped
		end
	else
		cand_model = 0
		if model == player_char then stable_ped = ped end
	end
	player_ped = ped
	read_cam()
	if not cam.ok or player_char == 0 then return end

	local okv, in_car = call("PED::IS_PED_IN_ANY_VEHICLE", "h,b->b", ped, false)
	in_car = okv and in_car == true
	local veh = nil
	if in_car then
		local okh, v = call("PED::GET_VEHICLE_PED_IS_USING", "h->h", ped)
		if okh and valid(v) then veh = v end
	end
	if not veh then in_car = false end
	if not in_car then block_veh = nil; allow_veh = nil end
	cur_veh = veh

	-- rádio do jogo
	local okr, radio_on = call("AUDIO::_GET_LOCAL_PLAYER_RADIO_IS_ON", "->b")
	radio_on = okr and radio_on == true
	local oki, idx = call("AUDIO::GET_PLAYER_RADIO_STATION_INDEX", "->i32")
	idx = if oki and type(idx) == "number" then idx else -1
	if idx ~= last_idx then
		if in_car then vise.log(string.format("[tocai] rádio: estação %d (%s)", idx, if radio_on then "ligado" else "desligado")) end
		if force_idx and idx ~= force_idx then force_idx = nil end
		last_idx = idx
	end
	local yield = in_car and radio_on and idx ~= bt_idx and idx ~= force_idx

	local px, py, pz = coords(ped)
	if px == nil then return end
	local me = player_char
	local m, d, pan, beh, op = "foot", 0, 0, 0, 0
	local note: string? = nil

	-- pareamentos que acabaram: carro sumiu ou foi destruído
	for ch, v in pair do
		if not valid(v) or dead_car(v) then
			pair[ch] = nil
			if ch == me then note = "Carro destruído - Bluetooth desconectado" end
		end
	end

	local fones = np.fones == true
	if fones and pair[me] then
		pair[me] = nil -- de fones o celular não fica no Bluetooth do carro
		note = "Fones de ouvido - Bluetooth do carro desconectado"
	end
	local veh_off = 0
	if in_car then veh_off = engine_off_for(veh, t) end
	local other_owns = in_car and other.char ~= 0 and pair[other.char] == veh and other_playing()
	if fones then
		m = "fone" -- a música está nos fones: sem carro, sem rádio, sem 3D
	elseif in_car and other_owns then
		m = "busy" -- este carro está tocando a música do outro personagem
		d, pan, beh = rel(px, py, pz)
	elseif in_car and veh ~= block_veh and (np.auto ~= false or allow_veh == veh or pair[me] == veh)
		and (veh_off == 0 or (pair[me] == veh and veh_off < ENGINE_SETTLE)) then
		if pair[me] ~= veh then
			pair[me] = veh
			if other.char ~= 0 and pair[other.char] == veh then pair[other.char] = nil end
		end
		m = if yield then "yield" else "car"
		d, pan, beh = rel(px, py, pz)
	elseif in_car and pair[me] == veh then
		pair[me] = nil -- motor desligou com você dentro
		note = "Motor desligado - Bluetooth desconectado"
	end

	if not in_car and pair[me] then
		if in_car_prev then
			vise.log("[tocai] saiu do carro com o motor " .. (if engine_on(pair[me]) then "ligado: Bluetooth continua" else "desligado"))
		end
		if engine_off_for(pair[me], t) >= ENGINE_SETTLE then
			pair[me] = nil
			note = "Motor desligado - tocando no celular"
		end
	end
	if m == "foot" and not in_car and pair[me] and not fones then
		local cx, cy, cz = coords(pair[me])
		if cx and dist3(cx, cy :: number, cz :: number, px, py :: number, pz :: number) <= BT_RANGE then
			m = "out"
			d, pan, beh = rel(cx, cy :: number, cz :: number)
			op = openness(pair[me])
		else
			pair[me] = nil
			note = "Bluetooth desconectado - tocando no celular"
		end
	end
	if m == "foot" then d, pan, beh = rel(px, py :: number, pz :: number) end
	if m == "car" then op = openness(veh) end

	if in_car ~= in_car_prev then
		in_car_prev = in_car
		if in_car and not fones then
			if m == "busy" then note = "Carro tocando a música do outro personagem - Som > Desconectar"
			elseif m == "yield" then note = "Rádio do jogo ligado - escolha Tocaí BT e aperte F6"
			elseif m == "car" then note = "Conectado ao carro (Bluetooth)" end
		end
	end
	if m ~= mode_prev then
		if m == "yield" and mode_prev == "car" then note = "Rádio do jogo ligado - Tocaí pausado (F6 toca)" end
		if m == "car" and mode_prev == "yield" then note = "Tocaí BT" end
		if m == "car" and mode_prev == "busy" then note = "Conectado ao carro (Bluetooth)" end
		if m == "fone" and mode_prev ~= "" and not note then note = "Fones de ouvido" end
		if mode_prev == "fone" and not note then
			note = if m == "car" then "Fones guardados - conectado ao carro" else "Fones guardados - tocando no celular"
		end
		mode_prev = m
	end
	if note then show_widget(note) end

	-- o outro personagem: a música dele sai do celular dele ou do carro pareado com ele
	local o = nil
	local function is_other(p): boolean
		if not valid(p) then return false end
		local okm2, m2 = call("ENTITY::GET_ENTITY_MODEL", "h->u32", p)
		return okm2 and m2 == other.char
	end
	if other.char ~= 0 and other.char ~= me and not (other.ped and is_other(other.ped)) then
		-- o jogo pode trocar o ped do personagem anterior: procura nos bancos do carro dele e por perto
		other.ped = nil
		local ov = pair[other.char]
		if ov and valid(ov) then
			for seat = -1, 6 do
				local oks, sp = call("VEHICLE::GET_PED_IN_VEHICLE_SEAT", "h,i32,b->h", ov, seat, false)
				if oks and sp and N.handle_valid(sp) and sp ~= ped and is_other(sp) then other.ped = sp; break end
			end
		end
		if not other.ped then
			local out = buffer.create(16)
			local okc, found = call("PED::GET_CLOSEST_PED", "v3,f32,b,b,buf,b,b,b,b->b", px, py, pz, 60.0, true, true, out, false, false, false, false)
			if okc and found == true then
				local cp = buffer.readstring(out, 0, 16)
				if N.handle_valid(cp) and cp ~= ped and is_other(cp) then other.ped = cp end
			end
		end
	end
	if other.char ~= 0 and other.char ~= me and not other.ped and pair[other.char] then
		-- não achou o personagem, mas o carro dele continua tocando: o som sai do carro
		local ov = pair[other.char]
		local cx, cy, cz = coords(ov)
		if cx and valid(ov) then
			if ov == veh then
				o = { c = other.char, m = "incar", d = 0, p = 0, b = 0 }
			else
				local od, opn, ob = rel(cx, cy :: number, cz :: number)
				if od <= OTHER_RANGE + 7 then
					o = { c = other.char, m = "out", d = r1(od), p = r2(opn), b = r2(ob), op = r2(openness(ov)) }
				end
			end
		else
			pair[other.char] = nil
		end
	end
	if other.ped and other.char ~= me and is_other(other.ped) then
		do
			local ox, oy, oz = coords(other.ped)
			if ox then
				local ov = pair[other.char]
				local cx, cy, cz = nil, nil, nil
				if ov then
					cx, cy, cz = coords(ov)
					if not cx or dist3(cx, cy :: number, cz :: number, ox, oy :: number, oz :: number) > BT_RANGE then
						pair[other.char] = nil
						ov = nil
					end
				end
				local okc, oc = call("PED::IS_PED_IN_ANY_VEHICLE", "h,b->b", other.ped, false)
				local o_in = okc and oc == true
				if ov and ov == veh then
					o = { c = other.char, m = "incar", d = 0, p = 0, b = 0 }
				elseif ov and cx then
					local od, opn, ob = rel(cx, cy :: number, cz :: number)
					o = { c = other.char, m = "out", d = r1(od), p = r2(opn), b = r2(ob), op = r2(openness(ov)) }
				else
					local od, opn, ob = rel(ox, oy :: number, oz :: number)
					-- no mesmo carro que você, com o seu celular pareado: uma música por carro
					local same = false
					if o_in and in_car then
						local okh2, v2 = call("PED::GET_VEHICLE_PED_IS_USING", "h->h", other.ped)
						same = okh2 and v2 == veh
					end
					if other_fones() then
						-- de fones: só um vazamento baixinho de bem perto
						o = { c = other.char, m = "fone", d = r1(od), p = r2(opn), b = r2(ob) }
					elseif same and (m == "car" or m == "yield") then
						o = { c = other.char, m = "mute", d = 0, p = 0, b = 0 }
					elseif od <= OTHER_RANGE + 7 then
						o = { c = other.char, m = "foot", d = r1(od), p = r2(opn), b = r2(ob), v = o_in }
					end
				end
			end
		end
	end

	local uw, inside, duck = env(ped, t)
	local bt = if (m == "car" or m == "yield" or m == "out") then 1 else 0
	-- desconectado na mão, ou pareamento automático desligado: o app oferece "Conectar ao carro"
	local blk = if in_car and not fones and m == "foot" and (veh == block_veh or np.auto == false) then 1 else 0
	local fp = 0
	local okf, first = call("CAMERA::IS_FIRST_PERSON_CAMERA_ACTIVE", "->b")
	if okf and first == true then fp = 1 end
	local pz = if paused then 1 else 0
	local a = { m = m, d = r1(d), p = r2(pan), b = r2(beh), c = me, o = o, op = r2(op), w = uw, i = inside, s = duck, bt = bt, blk = blk, fp = fp, pz = pz }
	local key = string.format("%s|%.1f|%.2f|%.2f|%.2f|%d%d%d%d%d%d%d", m, a.d, a.p, a.b, a.op, uw, inside, duck, bt, blk, fp, pz)
	if o then key ..= string.format("|%d|%s|%.1f|%.2f|%.2f|%s|%s", o.c, o.m, o.d, o.p, o.b, tostring(o.v), tostring(o.op)) end
	if key ~= last_written or t - scene_at > 2 then
		last_written = key
		scene_at = t
		vise.storage.set("a", a)
	end
end

-- ---- atalhos F5 / F6 / F7 ----------------------------------------------------------------------
local function send_key(op: string)
	key_seq += 1
	vise.storage.set("k", { seq = key_seq, op = op })
	vise.storage.set("key_seq", key_seq)
end

local function keys()
	for vk, op in KEYS do
		local down = vise.input.is_key_down(vk)
		local ok, jp = pcall(vise.input.just_pressed, vk)
		local pressed = (ok and jp == true) or (down and not was_down[vk])
		was_down[vk] = down
		if pressed and not app_open then
			if op == "windows" then
				if cur_veh then
					local k = vkey(cur_veh)
					local down = not windows[k]
					if down then
						call("VEHICLE::ROLL_DOWN_WINDOWS", "h->", cur_veh)
					else
						for w = 0, 3 do call("VEHICLE::ROLL_UP_WINDOW", "h,i32->", cur_veh, w) end
					end
					windows[k] = if down then true else nil
					show_widget(if down then "Vidros abaixados" else "Vidros fechados")
				end
			elseif np.armed ~= true or (np.playing ~= true and np.status ~= "loading") then
				-- os atalhos só mexem em música tocando; pausada ou parada, só o app volta a tocar
				-- (F5-F7 também abrem menus de outros mods, então nunca começam música do nada)
				show_widget(if np.armed == true then "Música pausada: continue pelo app" else "Abra o Tocaí no celular e dê play primeiro")
			elseif op == "toggle" and in_car_prev and mode_prev == "yield" then
				-- F6 com o rádio do jogo ligado: esta estação passa a ser a do Tocaí
				bt_idx = last_idx
				force_idx = last_idx
				vise.storage.set("bt_idx", bt_idx)
				vise.log(string.format("[tocai] estação %s aprendida como Tocaí BT", tostring(bt_idx)))
				send_key("resume")
				show_widget("Tocaí BT conectado")
			else
				send_key(if op == "toggle" then "pause" else op)
				show_widget(if op == "next" then "Próxima" elseif op == "prev" then "Anterior" else "Pausado")
			end
		end
	end
end

-- ---- estação "Tocaí BT" na roda de rádio --------------------------------------------------------
local station_id: number? = nil
local station_key: string? = nil
local station_next = 0
local station_tries = 0

local function station(t: number)
	if station_id or station_tries >= 12 or t < station_next then return end
	station_next = t + 5
	station_tries += 1
	if type(vise.gameui) ~= "table" or not vise.gameui.available() then return end
	if not station_key then
		local key = vise.gameui.picture_load("tocai_media/tocai_bt.png", "tocai_bt_tile")
		if type(key) == "string" then station_key = key end
	end
	local id, err = vise.gameui.radio.station_add("Tocaí BT", station_key)
	if type(id) == "number" then
		station_id = id
		vise.log("[tocai] estação Tocaí BT adicionada na roda de rádio (id " .. id .. ")")
	elseif station_tries == 12 then
		vise.log("[tocai] estação Tocaí BT recusada: " .. tostring(err))
	end
end

-- ---- jogo pausado (ESC) e save carregado -----------------------------------------------------------
-- Pausa: o relógio do jogo (GET_GAME_TIMER) para de andar -> a música pausa junto e volta ao sair do menu.
-- Save carregado / morte: tela preta ou de carregamento por mais de 2 s -> a música pausa de vez
-- (aperte tocar para continuar) e os pareamentos com carros acabam (os carros não existem mais).
local function game_state(t: number)
	local okg, ms = call("MISC::GET_GAME_TIMER", "->i32")
	if okg and type(ms) == "number" then
		if ms ~= game_ms then
			game_ms, game_ms_at = ms, t
			paused = false
		elseif t - game_ms_at > 0.3 then
			paused = true
		end
	end
	local okf, faded = call("CAMERA::IS_SCREEN_FADED_OUT", "->b")
	local okl, loading = call("DLC::GET_IS_LOADING_SCREEN_ACTIVE", "->b")
	local dark = (okf and faded == true) or (okl and loading == true)
	if dark then
		fade_since = fade_since or t
		if not reload_done and t - (fade_since :: number) > 2.0 then
			reload_done = true
			pair = {}
			block_veh, allow_veh = nil, nil
			if np.playing then
				send_key("pause")
				vise.log("[tocai] tela de carregamento: música pausada")
			end
		end
	else
		if reload_done then show_widget(if np.title ~= "" and np.armed == true then "Música pausada - continue pelo app" else nil) end
		fade_since, reload_done = nil, false
	end
	if t - hb_at > 0.4 then
		hb_at = t
		vise.storage.set("hb", { t = math.floor(t * 10), pz = if paused then 1 else 0 })
	end
end

local fones_t = 0
vise.on_tick(function()
	local t = vise.time.clock()
	keys()
	pcall(game_state, t)
	station(t)
	local dt = if fones_t > 0 then math.clamp(t - fones_t, 0, 0.5) else 0
	fones_t = t
	fones_tick(dt, np.fones == true and player_char ~= 0)
	if t >= scene_next then
		scene_next = t + SCENE_EVERY
		local ok, err = pcall(scene, t)
		if not ok and tostring(err) ~= last_err then
			last_err = tostring(err)
			vise.log("[tocai] cena: " .. last_err)
		end
	end
end)

-- ---- widget no topo da tela ----------------------------------------------------------------------
local font: number? = nil
local font_tried = false

local function ascii(s: string): string
	-- sem fonte própria, a fonte padrão não tem acentos
	local map = { ["á"]="a",["à"]="a",["â"]="a",["ã"]="a",["é"]="e",["ê"]="e",["í"]="i",["ó"]="o",["ô"]="o",["õ"]="o",["ú"]="u",["ç"]="c",
		["Á"]="A",["À"]="A",["Â"]="A",["Ã"]="A",["É"]="E",["Ê"]="E",["Í"]="I",["Ó"]="O",["Ô"]="O",["Õ"]="O",["Ú"]="U",["Ç"]="C" }
	return (string.gsub(s, "[\195][\128-\191]", function(c) return map[c] or "?" end))
end

local function fit(s: string, maxw: number): string
	if s == "" then return s end
	local w = vise.ui.measure_text(s, font)
	if w <= maxw then return s end
	local n = #s
	while n > 1 do
		n -= 1
		local cut = string.sub(s, 1, n)
		-- não corta no meio de um caractere UTF-8
		while n > 1 and string.byte(cut, #cut) and string.byte(cut, #cut) >= 0x80 and string.byte(cut, #cut) < 0xC0 do
			n -= 1
			cut = string.sub(s, 1, n)
		end
		if vise.ui.measure_text(cut .. "...", font) <= maxw then return cut .. "..." end
	end
	return "..."
end

vise.ui.on_hud(function()
	local t = vise.time.clock()
	if t > widget_until + 0.4 or np.title == "" and widget_note == "" then return end
	if not font_tried then
		font_tried = true
		font = vise.ui.load_font("tocai_media/tocai_font.ttf", 17)
	end
	local alpha = math.clamp((widget_until + 0.4 - t) / 0.4, 0, 1)
	local vw = vise.ui.viewport_size()
	if not vw or vw <= 0 then return end
	local w, h = 420, 70
	local x, y = math.floor((vw - w) / 2), 18
	local txt = function(s: string) return if font then s else ascii(s) end

	vise.ui.draw_rect(x, y, w, h, 0.04, 0.04, 0.04, 0.82 * alpha, 14)
	vise.ui.draw_rect(x, y + h - 3, w, 3, 0.11, 0.73, 0.33, 0.9 * alpha, 2)
	local tx = x + 14
	if np.art and np.art ~= "" then
		if vise.ui.draw_image(np.art, x + 11, y + 11, 48, 48, 1, 1, 1, alpha) then tx = x + 70 end
	end
	local pushed = font and vise.ui.push_font(font :: number)
	local line1 = if np.title ~= "" then np.title else "Tocaí"
	vise.ui.draw_text(tx, y + 12, fit(txt(line1), x + w - tx - 14), 1, 1, 1, alpha)
	local state = if mode_prev == "fone" then (if np.playing then "> Tocando" else "|| Pausado") elseif mode_prev == "yield" then "Rádio do jogo" elseif mode_prev == "busy" then "Esperando" elseif np.playing then "> Tocando" else "|| Pausado"
	local where = if mode_prev == "fone" then "fones de ouvido" elseif mode_prev == "car" then "Tocaí BT" elseif mode_prev == "out" then "no carro" elseif mode_prev == "busy" then "carro ocupado" else "celular"
	local line2 = if widget_note ~= "" then widget_note else (state .. "  ·  " .. where .. "  ·  F5 volta  F6 pausa  F7 próxima  F8 vidros")
	vise.ui.draw_text(tx, y + 38, fit(txt(line2), x + w - tx - 14), 0.72, 0.72, 0.72, alpha)
	if pushed then vise.ui.pop_font() end
end)

vise.on_unload(function(reason)
	if fones_prop then pcall(fones_prop.remove, fones_prop, reason) end
	if reason ~= "shutdown" and station_id then pcall(vise.gameui.radio.station_remove, station_id) end
	if station_key then pcall(vise.gameui.picture_release, station_key) end
end)

-- pede ao tocai_np.luau o que está tocando agora
vise.timer.after(1500, function() vise.events.emit("tocai.np_req", true) end)
vise.log("[tocai] som realista pronto (a pé, carro/Bluetooth, fones, outro personagem, ambiente; F5/F6/F7/F8)")
