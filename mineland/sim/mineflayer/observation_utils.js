const { viewer } = require("prismarine-viewer-colalab")
const ViewerManager = require("./viewer_manager");
const { Vec3 } = require("vec3");


function roundTo2(num) {
    return Math.round((num + Number.EPSILON) * 100) / 100;
}

/**
 * This utils class provides a set of functions to generate bots' observations.
 */
class ObservationUtils {

    /**
     * Get the observation of a bot.
     */
    static getObservation(bot, viewer_manager, tick) {

        let rgb_base64 = viewer_manager.getBotViewByName(bot.username)
        if (rgb_base64 === undefined) rgb_base64 = ""

        let main_hand = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('hand')]);
        let foot = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('feet')]);
        let leg = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('legs')]);
        let body = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('torso')]);
        let head = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('head')]);
        let off_hand = this.getEquipmentInfo(bot.inventory.slots[bot.getEquipmentDestSlot('off-hand')]);

        return {
            // ===== Basic Attributes =====
            name: bot.username,

            // ===== RGB Frames =====
            rgb_height: viewer_manager.image_height,
            rgb_width: viewer_manager.image_width,
            rgb: rgb_base64,

            // ===== Equipment =====
            // MineDojo Style
            equipment: {
                "name": [main_hand["name"], foot["name"], leg["name"], body["name"], head["name"], off_hand["name"]],
                "quantity": [main_hand["quantity"], foot["quantity"], leg["quantity"], body["quantity"], head["quantity"], off_hand["quantity"]],
                "variant": [main_hand["variant"], foot["variant"], leg["variant"], body["variant"], head["variant"], off_hand["variant"]],
                "cur_durability": [main_hand["cur_durability"], foot["cur_durability"], leg["cur_durability"], body["cur_durability"], head["cur_durability"], off_hand["cur_durability"]],
                "max_durability": [main_hand["max_durability"], foot["max_durability"], leg["max_durability"], body["max_durability"], head["max_durability"], off_hand["max_durability"]],
            },
            // MineLand Style
            equip: {
                "main hand": main_hand,
                "foot": foot,
                "leg": leg,
                "body": body,
                "head": head,
                "off hand": off_hand,
            },


            // ===== Inventory =====
            //MineDojo Style
            inventory:this.getSimplifiedInventoryInMinedojoStyle(bot.inventory),

            //MineLand Style
            inventory_full_slot_count: (bot.inventory.inventoryEnd - bot.inventory.inventoryStart) - bot.inventory.emptySlotCount(),
            inventory_empty_slot_count: bot.inventory.emptySlotCount(),
            inventory_slot_count: (bot.inventory.inventoryEnd - bot.inventory.inventoryStart),
            inventory_all: this.getSimplifiedInventory(bot.inventory),


            // ===== Voxels =====
            //MineDojo Style
            voxels: this.getVoxels(bot),
            // ===== Face Vector =====
            face_vector: this.getFaceVector(bot.entity.yaw, bot.entity.pitch),
            // ===== Life Statistics =====
            life_stats: {
                "life": roundTo2(bot.health),
                "oxygen": (bot.oxygenLevel !== undefined ? roundTo2(bot.oxygenLevel) : 20),
                "armor": "TODO",
                "food": roundTo2(bot.food),
                "saturation": roundTo2(bot.foodSaturation),
                "is_sleeping": bot.isSleeping,
                "xp": bot.experience.points,

                "xp_level": bot.experience.level,
                "xp_progress": roundTo2(bot.experience.progress),
            },

            // ===== Location Statistics =====
            location_stats: {
                "pos": [
                    roundTo2(bot.entity.position.x),
                    roundTo2(bot.entity.position.y),
                    roundTo2(bot.entity.position.z),
                ],
                "yaw": roundTo2(bot.entity.yaw),
                "pitch": roundTo2(bot.entity.pitch),
                "biome_id": "TODO",
                "rainfall": roundTo2(bot.rainState),
                "temperature": "TODO",
                "can_see_sky": "TODO",
                "is_raining": bot.isRaining,
                "light_level": "TODO",
                "sky_light_level": "TODO",
                "sun_brightness": "TODO",
                "sea_level": "TODO",

                "vel": [
                    roundTo2(bot.entity.velocity.x),
                    roundTo2(bot.entity.velocity.y),
                    roundTo2(bot.entity.velocity.z),
                ],
                "is_on_ground": bot.entity.onGround,
            },

            // ===== Time =====
            tick: tick,
            time: bot.time.timeOfDay,
            day: bot.time.day,
            age: bot.time.age,


            // ===== World =====
            difficulty: bot.game.difficulty,

            // ===== Physics Attributes =====
            control_state: JSON.stringify(bot.controlState),

            // ===== Target Entities =====
            target_entities: this.getTargetEntities(bot),

            // ===== Tags =====
            tags: bot.entity && bot.entity.metadata && bot.entity.metadata[14] 
                ? (Array.isArray(bot.entity.metadata[14]) ? bot.entity.metadata[14] : [])
                : [],

            // ===== Scoreboard =====
            scoreboard: {
                mission1: bot.mission1 !== undefined ? bot.mission1 : null,
                mission2: bot.mission2 !== undefined ? bot.mission2 : null,
                mission3: bot.mission3 !== undefined ? bot.mission3 : null,
                mission4: bot.mission4 !== undefined ? bot.mission4 : null,
                mission5: bot.mission5 !== undefined ? bot.mission5 : null,
                mission6: bot.mission6 !== undefined ? bot.mission6 : null,
                mission7: bot.mission7 !== undefined ? bot.mission7 : null,
                mission8: bot.mission8 !== undefined ? bot.mission8 : null,
                mission9: bot.mission9 !== undefined ? bot.mission9 : null,
                mission10: bot.mission10 !== undefined ? bot.mission10 : null,
                mission11: bot.mission11 !== undefined ? bot.mission11 : null,
                mission12: bot.mission12 !== undefined ? bot.mission12 : null,
                mission13: bot.mission13 !== undefined ? bot.mission13 : null,
                mission14: bot.mission14 !== undefined ? bot.mission14 : null,
                mission15: bot.mission15 !== undefined ? bot.mission15 : null,
                mission16: bot.mission16 !== undefined ? bot.mission16 : null,
                mission17: bot.mission17 !== undefined ? bot.mission17 : null,
                mission18: bot.mission18 !== undefined ? bot.mission18 : null,
                mission19: bot.mission19 !== undefined ? bot.mission19 : null,
                mission20: bot.mission20 !== undefined ? bot.mission20 : null,
                atk_ready: bot.atk_ready !== undefined ? bot.atk_ready : null,
                phase: bot.phase !== undefined ? bot.phase : null,
                meeting_1min: bot.meeting_1min !== undefined ? bot.meeting_1min : null,
                game_end: bot.game_end !== undefined ? bot.game_end : null,
                ghost: bot.ghost !== undefined ? bot.ghost : null,
                talk: bot.talk !== undefined ? bot.talk : null,
                area: bot.area !== undefined ? bot.area : null,
                doing_mission: bot.doing_mission !== undefined ? bot.doing_mission : null,
                reported_id: bot.reported_id !== undefined ? bot.reported_id : null,
                scoreboard_by_entity: bot.scoreboard || {},
            },

            // ===== Sound =====
            sound: "placeholder",
        }
    }

    /**
     * Get a simplified item object.
     * The returned object contains only the name and count of the item.
     */
    static simplifiedItem(item) {
        if (item === null) return null
        return {
            "name": item.name,
            "count": item.count,
        }
    }

    /**
     * Get the name of an item.
     */
    static getItemName(item, defaultValue = null) {
        if (item === null) return defaultValue
        return item.name
    }

    /**
     * Get the information of an equipment
     */
    static getEquipmentInfo(item) {
        if (item === null) { return {
            "name": "air",
            "quantity": 0,
            "variant": "",
            "cur_durability": 0,
            "max_durability": 0,
        }} else { return {
            "name": item.name,
            "quantity": item.count,
            "variant": item.enchants,
            "cur_durability": item.maxDurability - item.durabiliityUsed,
            "max_durability": item.maxDurability,
        }}
    }

    /**
     * Get a simplified inventory object.
     * The returned object contains a list of names and counts of the items.
     */
    static getSimplifiedInventory(inventory) {
        let result = {}
        const inventoryStart = inventory.inventoryStart;
        const inventoryEnd = inventory.inventoryEnd;
        for (let i = inventoryStart; i < inventoryEnd; i++) {
            if(inventory.slots[i] === null) continue
            result[i] = {
                "name": inventory.slots[i].name,
                "count": inventory.slots[i].count,
            }
        }
        return result
    }
    /**
     * Get a simplified inventory object of minedojo style.
     */
    static getSimplifiedInventoryInMinedojoStyle(inventory) {
        let result = {
            "name":[],
            "quantity":[],
            "cur_durability":[],
            "max_durability":[],
        }
        const inventoryStart = inventory.inventoryStart;
        const inventoryEnd = inventory.inventoryEnd;
        for (let i = inventoryStart; i < inventoryEnd; i++) {
            if(inventory.slots[i] == null) {
                result["name"].push(null);
                result["quantity"].push(null);
                result["cur_durability"].push(null);
                result["max_durability"].push(null);
                continue;
            }
            result["name"].push(inventory.slots[i].name);
            result["quantity"].push(inventory.slots[i].count);
            if(inventory.slots[i].maxDurability) {
                result["max_durability"].push(inventory.slots[i].maxDurability);
                result["cur_durability"].push(inventory.slots[i].maxDurability - inventory.slots[i].nbt.value.Damage.value);
            }
            else {
                result["max_durability"].push(null);
                result["cur_durability"].push(null);
            }
            
        }
        // console.log(result);
        return result;
    }
    
    static getVoxels(bot) {
        let voxels = {
            "block_name":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "is_collidable":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "is_tool_not_required":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]], 
            "blocks_movement":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "is_liquid":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "is_solid":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "can_burn":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "blocks_light":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
            "cos_look_vec_angle":[[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]],[[null,null,null],[null,null,null],[null,null,null]]],
        }

        // console.log(bot)
        if(!bot || !bot.entity) {
            return voxels;
        }
        for(let i = 0; i < 3; ++i) {
            for(let j = 0; j < 3; ++j) {
                for(let k = 0; k < 3; ++k){
                    
                    if(!('position' in bot.entity)) continue
                    let block = bot.blockAt(bot.entity.position.offset(i - 1, j - 1, k - 1));
                    if(block === null) continue
                    voxels.block_name[i][j][k] = block.name;
                    voxels.is_collidable[i][j][k] = block.diggable;
                    voxels.is_tool_not_required[i][j][k] = block.harvestTools?false: true;
                    voxels.is_liquid[i][j][k] = (block.boundingBox === 'empty' && block.name !== 'air');
                    voxels.is_solid[i][j][k] = block.boundingBox === 'block';
                    // todo : voxels.can_burn[i][j][k] = block.boundingBox === 'block';
                    voxels.blocks_light[i][j][k] = !block.transparent;
                    // todo : voxels.cos_look_vec_angle[i][j][k] = block.boundingBox === 'block';


                }  
            }
        }
        // console.log(JSON.stringify(voxels,null, 2));
        return voxels;
    }
    static getFaceVector(yaw, pitch) {
        let face_vector = [-Math.sin(yaw), Math.sin(pitch), -Math.cos(yaw)]
        return face_vector

    }
    // Function to convert yaw and pitch to 3D vector
    static getVectorFromYawPitch(yaw, pitch) {
        const horizontalAngle = yaw * (Math.PI / 180); // Convert to radians
        const verticalAngle = pitch * (Math.PI / 180); // Convert to radians

        const x = Math.cos(verticalAngle) * Math.sin(horizontalAngle);
        const y = Math.sin(verticalAngle);
        const z = Math.cos(verticalAngle) * Math.cos(horizontalAngle);

        return [x,y,z]
    }

    // Function to calculate the dot product between two vectors
    static calculateDotProduct(vector1, vector2) {
        return vector1[0] * vector2[0] + vector1[1] * vector2[1] + vector1[2] * vector2[2];
    }

    static getTargetEntities(bot) {
        let getName = (string) => string.substring(9, string.length - 2);

        // Precompute viewer state for in_sight check.
        // in_sight = (yaw frustum ±60°) AND (LOS raycast: no block between eyes).
        // EgocentricStateBuilder uses this flag to drop entities the bot
        // cannot visually see (vision-restricted ego).
        //
        // [mineamongus-thesis の修正] 公式の版から次の点を変えた（変えた理由は docs と README を参照）。
        // 試合のスクリプトが環境変数で切り替える（--condition。official では公式のまま）:
        //   MINEAMONGUS_OFFICIAL_SIGHT=1 … 1〜3 を公式のまま（①。--official-sight）
        //   MINEAMONGUS_NEAR_CORPSE=0    … 4 を入れない（②。--no-near-corpse）
        //  1. 向き：mineflayer の yaw は bot.lookAt と同じく atan2(-dx, -dz)（0 が北 -z、π が南 +z）。
        //     公式は atan2(-dx, dz) で南北が逆だった。角度の差の折り返しも、負の数の % で崩れないようにした。
        //  2. 死体（armor_stand）は床に半分埋まっている（立つ位置が床より 1.5 下）ので、狙う点を
        //     「立つ位置 + 1.5」（床の表面すれすれ）ではなく「立つ位置 + 2.0」（床の 0.5 上、体の高さ）にした。
        //  3. raycast で例外が出たら、見えない扱いにする（公式は見える扱いで、壁越しに見えることがあった）。
        //  4. 通報できる距離（水平 4 ブロック）以内の死体は、向きに関係なく見える扱いにする（見通しは確かめる）。
        //     人間は立ち止まると周りを見回すが、ボットは向きを変えないので、背中側 2 ブロックの死体に
        //     250 tick 気づかないことがあった（game3 の Martin）。
        // どの理由で見えない扱いにしたかを "sight" に残す（"ok" | "fov" | "blocked" | "error" | "no_eye"）。
        const OFFICIAL_SIGHT = process.env.MINEAMONGUS_OFFICIAL_SIGHT === '1';
        const NEAR_CORPSE = process.env.MINEAMONGUS_NEAR_CORPSE !== '0';
        const botEye = bot.entity ? bot.entity.position.offset(0, 1.62, 0) : null;
        const botYaw = bot.entity ? bot.entity.yaw : 0;
        const FOV_HALF = Math.PI / 3; // ±60° horizontal
        const CORPSE_NEAR = 4.0;      // この水平距離以内の死体は向きを問わない（データパックの通報の距離）
        const TWO_PI = 2 * Math.PI;

        const entities = Object.values(bot.entities).filter(entity => {
            if (entity.name === 'armor_stand') return true;
            if (entity.type === 'player' && entity.username && entity.username !== bot.username) return true;
            return entity.metadata && entity.metadata[2];
        }).map((entity) => {
            const {position, metadata, name} = entity;
            let entityName;
            if (entity.type === 'player') {
                entityName = entity.username;
            } else {
                entityName = name === 'armor_stand' ? 'armor_stand' : getName(metadata[2]);
            }

            // ── in_sight (LOS + frustum) ──
            let in_sight = true;
            let sight = "ok";
            if (OFFICIAL_SIGHT) {
                // ── 公式のまま（4 だけは MINEAMONGUS_NEAR_CORPSE で足せる） ──
                if (botEye && position) {
                    const targetEye = position.offset(0, 1.5, 0); // ~eye height for players/stands
                    const dx = targetEye.x - botEye.x;
                    const dy = targetEye.y - botEye.y;
                    const dz = targetEye.z - botEye.z;
                    const dist = Math.sqrt(dx * dx + dy * dy + dz * dz);

                    // Frustum: yaw delta vs angle-to-target (ignore pitch).
                    // Minecraft yaw: 0=south(+z), 90=west(-x), 180=north(-z), 270=east(+x).
                    // angleToTarget in same convention = atan2(-dx, dz).
                    const nearCorpse = NEAR_CORPSE && name === 'armor_stand' && Math.hypot(dx, dz) <= CORPSE_NEAR;
                    const angleToTarget = Math.atan2(-dx, dz);
                    const yawDiff = ((botYaw - angleToTarget + Math.PI) % (2 * Math.PI)) - Math.PI;
                    if (!nearCorpse && Math.abs(yawDiff) > FOV_HALF) {
                        in_sight = false;
                        sight = "fov";
                    }

                    // LOS raycast (only if frustum already passes).
                    if (in_sight && dist > 0.5 && bot.world && bot.world.raycast) {
                        try {
                            const dir = new Vec3(dx / dist, dy / dist, dz / dist);
                            const hit = bot.world.raycast(botEye, dir, dist - 0.4);
                            if (hit) {
                                in_sight = false;
                                sight = "blocked";
                            }
                        } catch (e) {
                            // raycast edge cases (unloaded chunks etc.): default to visible
                        }
                    }
                }
            } else if (botEye && position) {
                const aim = name === 'armor_stand' ? 2.0 : 1.5;  // 死体は体の高さ、人は目の高さ
                const targetEye = position.offset(0, aim, 0);
                const dx = targetEye.x - botEye.x;
                const dy = targetEye.y - botEye.y;
                const dz = targetEye.z - botEye.z;
                const dist = Math.sqrt(dx * dx + dy * dy + dz * dz);

                // Frustum: yaw delta vs angle-to-target (ignore pitch).
                // mineflayer yaw (radians): 0 = north (-z), π/2 = west (-x), π = south (+z).
                // The yaw that looks at the target is atan2(-dx, -dz) (same as bot.lookAt).
                const nearCorpse = NEAR_CORPSE && name === 'armor_stand' && Math.hypot(dx, dz) <= CORPSE_NEAR;
                if (dist > 0.5 && !nearCorpse) {
                    const angleToTarget = Math.atan2(-dx, -dz);
                    let yawDiff = (botYaw - angleToTarget) % TWO_PI;
                    if (yawDiff > Math.PI) yawDiff -= TWO_PI;
                    if (yawDiff < -Math.PI) yawDiff += TWO_PI;
                    if (Math.abs(yawDiff) > FOV_HALF) {
                        in_sight = false;
                        sight = "fov";
                    }
                }

                // LOS raycast (only if frustum already passes).
                if (in_sight && dist > 0.5) {
                    if (!bot.world || !bot.world.raycast) {
                        in_sight = false;
                        sight = "error";
                    } else {
                        try {
                            const dir = new Vec3(dx / dist, dy / dist, dz / dist);
                            const hit = bot.world.raycast(botEye, dir, dist - 0.4);
                            if (hit) {
                                in_sight = false;
                                sight = "blocked";
                            }
                        } catch (e) {
                            // 例外（読み込まれていないチャンクなど）は見えない扱い
                            in_sight = false;
                            sight = "error";
                        }
                    }
                }
            } else {
                in_sight = false;
                sight = "no_eye";
            }

            return {
                "name": entityName,
                "kind": name,
                "health": metadata ? metadata[9] : null,
                "distance": bot.entity ? bot.entity.position.distanceTo(position) : null,
                "in_sight": in_sight,
                "sight": sight,
                position,
            };
        });
        return entities;
    }
}

module.exports = ObservationUtils;
