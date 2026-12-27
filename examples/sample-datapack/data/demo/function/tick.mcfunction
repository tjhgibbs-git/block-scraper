execute as @a at @s if block ~ ~-0.1 ~ minecraft:gold_block unless entity @s[nbt={active_effects:[{id:"minecraft:levitation"}]}] run function demo:launch
