from app.models.work_order import WorkOrder
from tests.conftest import auth_headers, get_token


async def test_admin_can_create_section_and_equipment_inside_area(client, seed_data):
    headers = auth_headers(await get_token(client, "admin@test.com"))
    plant_area = await client.post(
        "/api/catalogs/plant-areas", json={"name": "Área nueva"}, headers=headers
    )
    assert plant_area.status_code == 201
    plant_area_id = plant_area.json()["id"]

    section = await client.post(
        f"/api/catalogs/plant-areas/{plant_area_id}/sections",
        json={"name": "Sección nueva"},
        headers=headers,
    )
    assert section.status_code == 201
    section_id = section.json()["section_id"]

    equipment = await client.post(
        "/api/catalogs/equipment",
        json={"name": "Equipo nuevo", "area_id": section_id, "plant_area_id": plant_area_id},
        headers=headers,
    )
    assert equipment.status_code == 201
    assert equipment.json()["plant_area_id"] == plant_area_id

    hierarchy = await client.get("/api/catalogs/hierarchy", headers=headers)
    area_node = next(item for item in hierarchy.json() if item["id"] == plant_area_id)
    section_node = next(item for item in area_node["sections"] if item["id"] == section_id)
    assert [item["name"] for item in section_node["equipment"]] == ["Equipo nuevo"]


async def test_linking_and_unlinking_catalog_does_not_rewrite_historical_ot(
    client, seed_data, db_session_factory
):
    headers = auth_headers(await get_token(client, "admin@test.com"))
    plant_area = await client.post(
        "/api/catalogs/plant-areas", json={"name": "Área histórica"}, headers=headers
    )
    plant_area_id = plant_area.json()["id"]

    async with db_session_factory() as db:
        order = WorkOrder(
            ot_number="OT-HIERARCHY-HISTORY",
            title="Historial a conservar",
            description="No cambiar la clasificación histórica",
            plant_area="Área antigua",
            area_id=seed_data["area"].id,
            equipment_id=seed_data["equipment"].id,
            maintenance_type="CORRECTIVE",
            created_by_user_id=seed_data["admin"].id,
        )
        db.add(order)
        await db.commit()
        order_id = order.id

    linked = await client.post(
        f"/api/catalogs/plant-areas/{plant_area_id}/sections/{seed_data['area'].id}",
        json={},
        headers=headers,
    )
    assert linked.status_code == 201

    unlinked = await client.delete(
        f"/api/catalogs/plant-areas/{plant_area_id}/sections/{seed_data['area'].id}",
        headers=headers,
    )
    assert unlinked.status_code == 204

    async with db_session_factory() as db:
        saved = await db.get(WorkOrder, order_id)
        assert saved.plant_area == "Área antigua"
        assert saved.area_id == seed_data["area"].id
        assert saved.equipment_id == seed_data["equipment"].id


async def test_worker_cannot_change_area_section_hierarchy(client, seed_data):
    headers = auth_headers(await get_token(client, "ortiz@test.com"))
    plant_area = await client.post(
        "/api/catalogs/plant-areas", json={"name": "Área solo admin"},
        headers=auth_headers(await get_token(client, "admin@test.com")),
    )
    response = await client.post(
        f"/api/catalogs/plant-areas/{plant_area.json()['id']}/sections",
        json={"name": "Sección no autorizada"},
        headers=headers,
    )
    assert response.status_code == 403
