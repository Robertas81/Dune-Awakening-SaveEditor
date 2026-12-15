import json

from dune_save_editor.catalog import (
    CatalogItem,
    catalog_from_fmodel,
    default_item_stats,
    fresh_item_stats,
    load_catalog,
    write_catalog,
)


def test_catalog_from_fmodel_extracts_item_fields(tmp_path):
    source = tmp_path / "CDT_BaseItems.json"
    source.write_text(
        json.dumps(
            {
                "Rows": {
                    "SpiceFiber": {
                        "StaticData": {
                            "Name": {"LocalizedString": "Spice Fiber"},
                            "ShortDesc": {"SourceString": "A useful material."},
                            "ItemTags": ["Items.Resource"],
                            "bIsEnabled": True,
                            "ItemSize": 2.5,
                        },
                        "StackAndDurability": {"MaxStackSize": 100, "MaxDurability": 0},
                        "bIsDeprecated": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    items = catalog_from_fmodel(source)

    assert len(items) == 1
    assert items[0].template_id == "SpiceFiber"
    assert items[0].display_name == "Spice Fiber"
    assert items[0].max_stack_size == 100
    assert items[0].item_size == 2.5
    assert items[0].category == "Resource"
    assert "FItemStackAndDurabilityStats" in default_item_stats(items[0])


def test_catalog_directory_merges_sources_and_deduplicates_ids(tmp_path):
    items_dir = tmp_path / "Items"
    base_dir = items_dir / "BaseItems"
    quality_dir = items_dir / "Quality"
    base_dir.mkdir(parents=True)
    quality_dir.mkdir()
    base_rows = {
        "D_LegacyBlade": {
            "StaticData": {
                "Name": {"LocalizedString": "Legacy Blade"},
                "ShortDesc": {"LocalizedString": "An older weapon."},
                "ItemTags": ["Items.Holsters.MeleeWeapons.ShortBlade"],
                "bIsEnabled": True,
            },
            "StackAndDurability": {"MaxStackSize": 1, "MaxDurability": 100},
            "bIsDeprecated": True,
        },
        "SpiceFiber": {
            "StaticData": {
                "Name": {"LocalizedString": "Spice Fiber"},
                "ItemTags": ["Items.Resources"],
            },
            "StackAndDurability": {"MaxStackSize": 100},
        },
    }
    base_table = {
        "Properties": {"RowStruct": {"ObjectName": "Class'BaseItemTableRow'"}},
        "Rows": base_rows,
    }
    (items_dir / "CDT_BaseItems.json").write_text(json.dumps(base_table), encoding="utf-8")
    (base_dir / "DT_BaseItems_Weapons.json").write_text(
        json.dumps({**base_table, "Rows": {"D_LegacyBlade": base_rows["D_LegacyBlade"]}}),
        encoding="utf-8",
    )
    (base_dir / "DT_BaseItems_Resources.json").write_text(
        json.dumps({**base_table, "Rows": {"SpiceFiber": base_rows["SpiceFiber"]}}),
        encoding="utf-8",
    )
    (items_dir / "DT_ItemTableWeapons.json").write_text(
        json.dumps(
            {
                "Properties": {"RowStruct": {"ObjectName": "Class'WeaponItemTableRow'"}},
                "Rows": {"LegacyBlade": {}, "SPICEFIBER": {}, "NewBlade": {}},
            }
        ),
        encoding="utf-8",
    )
    (items_dir / "CDT_InventoryItems.json").write_text(
        json.dumps(
            {
                "Rows": {
                    "Starter": {
                        "m_Items": [
                            {"TemplateId": {"Name": "LegacyBlade"}},
                            {"TemplateId": {"Name": "ReferencedOnly"}},
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (items_dir / "DA_ItemsAndRecipesToRemove.json").write_text(
        json.dumps({"Properties": {"m_ItemsToRemove": ["LegacyBlade"]}}),
        encoding="utf-8",
    )
    (quality_dir / "DA_StatChangesPerQuality.json").write_text(
        json.dumps(
            {
                "Properties": {
                    "StatChangesPerItemTag": [
                        {
                            "Key": {"TagDictionary": [{"TagName": "Items.Holsters.MeleeWeapons"}]},
                            "Value": {
                                "StatChangePercentagePerQuality": [
                                    {
                                        "StatChangePercentagesPerQualityCurve": {
                                            "ObjectName": "CurveFloat'CF_TestQuality'"
                                        }
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (quality_dir / "CF_TestQuality.json").write_text(
        json.dumps(
            {
                "Properties": {
                    "FloatCurve": {"Keys": [{"Time": level, "Value": 1.0} for level in range(6)]}
                }
            }
        ),
        encoding="utf-8",
    )

    items = catalog_from_fmodel(items_dir)
    by_id = {item.template_id.casefold(): item for item in items}

    assert len(items) == len(by_id) == 5
    assert by_id["legacyblade"].display_name == "Legacy Blade"
    assert by_id["legacyblade"].source_name == "Legacy Blade"
    assert by_id["legacyblade"].category == "Weapons"
    assert by_id["legacyblade"].deprecated is True
    assert by_id["legacyblade"].status == "removed"
    assert by_id["legacyblade"].quality_levels == ()
    assert by_id["d_legacyblade"].display_name == "Legacy Blade"
    assert by_id["d_legacyblade"].status == "deprecated"
    assert by_id["spicefiber"].quality_levels == ()
    assert by_id["newblade"].display_name == "New Blade"
    assert by_id["newblade"].status == "unlocalized"
    assert by_id["referencedonly"].category == "Referenced Items"
    assert sum(item.template_id.casefold() == "spicefiber" for item in items) == 1


def test_catalog_excludes_ability_and_gadget_definitions(tmp_path):
    items_dir = tmp_path / "Items"
    base_dir = items_dir / "BaseItems"
    base_dir.mkdir(parents=True)
    base_rows = {
        "D_TestGadget": {
            "StaticData": {"Name": {"LocalizedString": "Test Gadget"}},
        },
        "SpiceFiber": {
            "StaticData": {
                "Name": {"LocalizedString": "Spice Fiber"},
                "ItemTags": ["Items.Resources"],
            },
        },
    }
    base_table = {
        "Properties": {"RowStruct": {"ObjectName": "Class'BaseItemTableRow'"}},
        "Rows": base_rows,
    }
    (items_dir / "CDT_BaseItems.json").write_text(json.dumps(base_table), encoding="utf-8")
    (base_dir / "DT_BaseItems_Gadgets.json").write_text(
        json.dumps({**base_table, "Rows": {"D_TestGadget": base_rows["D_TestGadget"]}}),
        encoding="utf-8",
    )
    (base_dir / "DT_BaseItems_Resources.json").write_text(
        json.dumps({**base_table, "Rows": {"SpiceFiber": base_rows["SpiceFiber"]}}),
        encoding="utf-8",
    )
    (items_dir / "DT_ItemTableAbilities.json").write_text(
        json.dumps(
            {
                "Properties": {"RowStruct": {"ObjectName": "Class'AbilityItemTableRow'"}},
                "Rows": {"TestAbility": {}},
            }
        ),
        encoding="utf-8",
    )
    (items_dir / "DT_ItemTableVehicleAbilities.json").write_text(
        json.dumps(
            {
                "Properties": {"RowStruct": {"ObjectName": "Class'VehicleAbilityItemTableRow'"}},
                "Rows": {"TestVehicleAbility": {}},
            }
        ),
        encoding="utf-8",
    )

    items = catalog_from_fmodel(items_dir)

    assert [item.template_id for item in items] == ["SpiceFiber"]
    assert {item.category for item in items}.isdisjoint(
        {"Abilities", "Gadgets", "Vehicle Abilities"}
    )


def test_catalog_adds_grades_to_augments_with_per_quality_data(tmp_path):
    items_dir = tmp_path / "Items"
    base_dir = items_dir / "BaseItems"
    base_dir.mkdir(parents=True)
    base_rows = {
        "GradedAugment": {
            "StaticData": {
                "Name": {"LocalizedString": "Graded Augment"},
                "ItemTags": ["Items.Augment.Ranged"],
            }
        },
        "DeprecatedAugment": {
            "StaticData": {
                "Name": {"LocalizedString": "Deprecated Augment"},
                "ItemTags": ["Items.Augment.Ranged"],
            },
            "bIsDeprecated": True,
        },
    }
    base_table = {
        "Properties": {"RowStruct": {"ObjectName": "Class'BaseItemTableRow'"}},
        "Rows": base_rows,
    }
    (items_dir / "CDT_BaseItems.json").write_text(json.dumps(base_table), encoding="utf-8")
    (base_dir / "DT_BaseItems_Augments.json").write_text(json.dumps(base_table), encoding="utf-8")
    augment_data = {"ObjectName": "AugmentStatsPerQualityDataAsset'DA_TEST_GradedAugment'"}
    (items_dir / "DT_ItemTable_Augments.json").write_text(
        json.dumps(
            {
                "Properties": {"RowStruct": {"ObjectName": "Class'AugmentItemTableRow'"}},
                "Rows": {
                    "GradedAugment": {"AugmentStaticStats": {"AugmentData": augment_data}},
                    "DeprecatedAugment": {"AugmentStaticStats": {"AugmentData": augment_data}},
                    "ExportOnlyAugment": {"AugmentStaticStats": {"AugmentData": augment_data}},
                    "---": {"AugmentStaticStats": {"AugmentData": None}},
                },
            }
        ),
        encoding="utf-8",
    )

    by_id = {item.template_id: item for item in catalog_from_fmodel(items_dir)}

    assert by_id["GradedAugment"].quality_levels == (1, 2, 3, 4, 5)
    assert by_id["ExportOnlyAugment"].quality_levels == (1, 2, 3, 4, 5)
    assert by_id["DeprecatedAugment"].quality_levels == ()
    assert by_id["---"].quality_levels == ()


def test_catalog_adds_grades_only_to_supported_equipment_tags(tmp_path):
    items_dir = tmp_path / "Items"
    base_dir = items_dir / "BaseItems"
    quality_dir = items_dir / "Quality"
    base_dir.mkdir(parents=True)
    quality_dir.mkdir()
    base_rows = {
        "ScoutArmor": {
            "StaticData": {
                "Name": {"LocalizedString": "Scout Armor"},
                "ItemTags": ["Items.Clothes.ScoutArmor.Head"],
            }
        },
        "CosmeticJacket": {
            "StaticData": {
                "Name": {"LocalizedString": "Cosmetic Jacket"},
                "ItemTags": ["Items.Clothes.Social.Torso"],
            }
        },
        "HoltzmanShield": {
            "StaticData": {
                "Name": {"LocalizedString": "Holtzman Shield"},
                "ItemTags": ["Items.Holsters.UtilityTools.Shield"],
            }
        },
        "SuspensorBelt": {
            "StaticData": {
                "Name": {"LocalizedString": "Suspensor Belt"},
                "ItemTags": ["Items.Holsters.UtilityTools.Suspensor.Unique"],
            }
        },
        "PowerPack": {
            "StaticData": {
                "Name": {"LocalizedString": "Power Pack"},
                "ItemTags": ["Items.Holsters.UtilityTools.Power"],
            }
        },
        "QuestShield": {
            "StaticData": {
                "Name": {"LocalizedString": "Quest Shield"},
                "ItemTags": [
                    "Items.Holsters.UtilityTools.Shield",
                    "Items.ExcludeFromLootSystem",
                ],
            }
        },
        "UnlocalizedShield": {
            "StaticData": {
                "ItemTags": ["Items.Holsters.UtilityTools.Shield"],
            }
        },
        "DeprecatedShield": {
            "StaticData": {
                "Name": {"LocalizedString": "Deprecated Shield"},
                "ItemTags": ["Items.Holsters.UtilityTools.Shield"],
            },
            "bIsDeprecated": True,
        },
    }
    base_table = {
        "Properties": {"RowStruct": {"ObjectName": "Class'BaseItemTableRow'"}},
        "Rows": base_rows,
    }
    (items_dir / "CDT_BaseItems.json").write_text(json.dumps(base_table), encoding="utf-8")
    (base_dir / "DT_BaseItems_MiscEquipment.json").write_text(
        json.dumps(base_table), encoding="utf-8"
    )
    (quality_dir / "DA_StatChangesPerQuality.json").write_text(
        json.dumps(
            {
                "Properties": {
                    "StatChangesPerItemTag": [
                        {
                            "Key": {"TagDictionary": [{"TagName": "Items.Clothes.ScoutArmor"}]},
                            "Value": {
                                "StatChangePercentagePerQuality": [
                                    {
                                        "StatChangePercentagesPerQualityCurve": {
                                            "ObjectName": "CurveFloat'CF_ArmorQuality'"
                                        }
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (quality_dir / "CF_ArmorQuality.json").write_text(
        json.dumps(
            {
                "Properties": {
                    "FloatCurve": {"Keys": [{"Time": level, "Value": 1.0} for level in range(6)]}
                }
            }
        ),
        encoding="utf-8",
    )

    by_id = {item.template_id: item for item in catalog_from_fmodel(items_dir)}

    assert by_id["ScoutArmor"].quality_levels == (1, 2, 3, 4, 5)
    assert by_id["CosmeticJacket"].quality_levels == ()
    assert by_id["HoltzmanShield"].quality_levels == (1, 2, 3, 4, 5)
    assert by_id["SuspensorBelt"].quality_levels == (1, 2, 3, 4, 5)
    assert by_id["PowerPack"].quality_levels == ()
    assert by_id["QuestShield"].quality_levels == ()
    assert by_id["UnlocalizedShield"].quality_levels == ()
    assert by_id["DeprecatedShield"].quality_levels == ()


def test_catalog_cleans_placeholder_marker_but_keeps_source_name(tmp_path):
    source = tmp_path / "CDT_BaseItems.json"
    source.write_text(
        json.dumps(
            {
                "Rows": {
                    "SandbikeInventory_7": {
                        "StaticData": {
                            "Name": {"LocalizedString": "PH_Chromium Sandbike Inventory"},
                            "bIsEnabled": True,
                        },
                        "bIsDeprecated": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    item = catalog_from_fmodel(source)[0]

    assert item.display_name == "Chromium Sandbike Inventory"
    assert item.source_name == "PH_Chromium Sandbike Inventory"
    assert item.status == "placeholder"


def test_catalog_uses_exported_string_table_and_preserves_template_id(tmp_path):
    dune_dir = tmp_path / "Dune"
    items_dir = dune_dir / "Systems" / "Items"
    localization_dir = dune_dir / "Localization"
    items_dir.mkdir(parents=True)
    localization_dir.mkdir()
    (items_dir / "CDT_BaseItems.json").write_text(
        json.dumps(
            {
                "Rows": {
                    "WayOfTheMisr": {
                        "StaticData": {
                            "Name": {
                                "TableId": (
                                    "/Game/Dune/Localization/"
                                    "ST_Localization_Items.ST_Localization_Items"
                                ),
                                "Key": "ITEMS/WEAPON_WAY_OF_THE_MISR_NAME",
                                "LocalizedString": "Stale Name",
                            }
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (localization_dir / "ST_Localization_Items.json").write_text(
        json.dumps(
            [
                {
                    "StringTable": {
                        "KeysToEntries": {"ITEMS/WEAPON_WAY_OF_THE_MISR_NAME": "Way of the Misr"}
                    }
                }
            ]
        ),
        encoding="utf-8",
    )

    item = catalog_from_fmodel(items_dir)[0]

    assert item.template_id == "WayOfTheMisr"
    assert item.display_name == "Way of the Misr"
    assert item.source_name == "Way of the Misr"


def test_removed_vehicle_rank_name_falls_back_to_readable_identifier(tmp_path):
    items_dir = tmp_path / "Items"
    items_dir.mkdir()
    (items_dir / "CDT_BaseItems.json").write_text(
        json.dumps(
            {
                "Rows": {
                    "D_SandbikeInventory_5": {
                        "StaticData": {"Name": {"LocalizedString": "Adept Sandbike Inventory"}},
                        "bIsDeprecated": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (items_dir / "DT_ItemTableBuildables.json").write_text(
        json.dumps(
            {
                "Properties": {"RowStruct": {"ObjectName": "Class'BuildableItemTableRow'"}},
                "Rows": {"SandbikeInventory_5": {}},
            }
        ),
        encoding="utf-8",
    )
    (items_dir / "DA_ItemsAndRecipesToRemove.json").write_text(
        json.dumps({"Properties": {"m_ItemsToRemove": ["SandbikeInventory_5"]}}),
        encoding="utf-8",
    )

    by_id = {item.template_id: item for item in catalog_from_fmodel(items_dir)}

    assert by_id["D_SandbikeInventory_5"].display_name == "Sandbike Inventory 5"
    assert by_id["SandbikeInventory_5"].display_name == "Sandbike Inventory 5"
    assert by_id["SandbikeInventory_5"].template_id == "SandbikeInventory_5"


def test_catalog_version_two_round_trip_preserves_category(tmp_path):
    source = tmp_path / "CDT_BaseItems.json"
    source.write_text(
        json.dumps(
            {
                "Rows": {
                    "SpiceFiber": {
                        "StaticData": {
                            "Name": {"LocalizedString": "Spice Fiber"},
                            "ItemTags": ["Items.Resource"],
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    destination = tmp_path / "catalog.json"

    write_catalog(catalog_from_fmodel(source), destination)
    loaded = load_catalog(destination)

    assert loaded[0].category == "Resource"


def test_fresh_item_stats_strips_augments_and_restores_full_durability():
    item = CatalogItem(
        template_id="TestRifle",
        display_name="Test Rifle",
        description="",
        max_stack_size=1,
        max_durability=120.0,
        item_size=3.0,
        tags=("Items.Holsters.RangedWeapons",),
        enabled=True,
        deprecated=False,
        category_name="Weapons",
    )
    damaged_modded = json.dumps(
        {
            "FItemStackAndDurabilityStats": [
                [],
                {"CurrentDurability": 12.5, "DecayedMaxDurability": 80.0},
            ],
            "FAugmentedItemStats": [
                [],
                {
                    "AppliedAugments": [{"Name": "T6_Augment_Acuracy1"}],
                    "AppliedAugmentQualities": [5],
                    "AppliedAugmentRollData": [
                        {"StatRolls": [1.0], "AppliedEffectIndices": []}
                    ],
                    "AugmentedItemHash": 12345,
                },
            ],
            "FExtraCustomData": {"KeepMe": True},
        }
    )

    cleaned = json.loads(fresh_item_stats(item, damaged_modded))
    assert "FAugmentedItemStats" not in cleaned
    assert cleaned["FItemStackAndDurabilityStats"] == [
        [],
        {"DecayedMaxDurability": 120.0, "CurrentDurability": 120.0},
    ]
    assert cleaned["FExtraCustomData"] == {"KeepMe": True}
    assert fresh_item_stats(item, None) == default_item_stats(item)
    assert fresh_item_stats(item, "{bad json") == default_item_stats(item)
