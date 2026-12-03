"""Правки контрактов B2: папки/владелец/департамент в documents, пользователи в access.

Скрипт идемпотентен: повторный запуск ничего не дублирует.
"""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def patch(path: str, pairs: list[tuple[str, str]]) -> None:
    target = ROOT / path
    text = io.open(target, encoding="utf-8-sig").read()
    for anchor, insertion in pairs:
        if insertion.strip() and insertion.splitlines()[0].strip() in text:
            continue
        if anchor not in text:
            raise SystemExit(f"якорь не найден в {path}: {anchor[:60]!r}")
        text = text.replace(anchor, insertion + anchor, 1)
    io.open(target, "w", encoding="utf-8").write(text)
    print("обновлён", path)


DOC_OWNER = """        owner:
          type: object
          nullable: true
          properties:
            id: { type: string }
            display_name: { type: string }
        department: { type: string, maxLength: 100 }
        folder_id: { type: string, nullable: true }
"""

DOC_FOLDERS_PATHS = """  /v1/folders:
    get:
      tags: [wiki]
      operationId: documents.listFolders
      summary: Папки пространства (дерево)
      parameters:
        - name: space_id
          in: query
          required: true
          schema: { type: string }
        - name: parent_id
          in: query
          schema: { type: string }
      responses:
        "200":
          description: Список папок
          content:
            application/json:
              schema: { $ref: "#/components/schemas/FolderList" }
        "401": { $ref: "#/components/responses/Problem" }
    post:
      tags: [admin]
      operationId: documents.createFolder
      summary: Создать папку (admin)
      parameters:
        - $ref: "#/components/parameters/IdempotencyKey"
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/CreateFolderRequest" }
      responses:
        "201":
          description: Папка создана
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Folder" }
        "401": { $ref: "#/components/responses/Problem" }
        "403": { $ref: "#/components/responses/Problem" }
        "409": { $ref: "#/components/responses/Problem" }

  /v1/folders/{folderId}:
    parameters:
      - name: folderId
        in: path
        required: true
        schema: { type: string }
    patch:
      tags: [admin]
      operationId: documents.updateFolder
      summary: Переименовать/переместить папку (admin)
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UpdateFolderRequest" }
      responses:
        "200":
          description: Обновлено
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Folder" }
        "404": { $ref: "#/components/responses/Problem" }
    delete:
      tags: [admin]
      operationId: documents.deleteFolder
      summary: Удалить пустую папку (admin)
      responses:
        "204": { description: Удалено }
        "409": { $ref: "#/components/responses/Problem" }

"""

DOC_FOLDER_SCHEMAS = """    Folder:
      type: object
      required: [id, space_id, name, created_at, updated_at]
      properties:
        id: { type: string }
        space_id: { type: string }
        name: { type: string, maxLength: 100 }
        parent_id: { type: string, nullable: true }
        document_count: { type: integer, minimum: 0 }
        created_at: { type: string, format: date-time }
        updated_at: { type: string, format: date-time }

    FolderList:
      type: object
      required: [items]
      properties:
        items:
          type: array
          items: { $ref: "#/components/schemas/Folder" }

    CreateFolderRequest:
      type: object
      required: [space_id, name]
      properties:
        space_id: { type: string }
        name: { type: string, minLength: 1, maxLength: 100 }
        parent_id: { type: string }

    UpdateFolderRequest:
      type: object
      minProperties: 1
      properties:
        name: { type: string, minLength: 1, maxLength: 100 }
        parent_id: { type: string, nullable: true }

"""

ACCESS_PATHS = """  /v1/users:
    get:
      tags: [admin]
      operationId: access.listUsers
      summary: Пользователи и их роли (admin)
      parameters:
        - name: q
          in: query
          schema: { type: string, maxLength: 200 }
        - name: role
          in: query
          schema: { $ref: "#/components/schemas/Role" }
        - name: space_id
          in: query
          schema: { type: string }
        - name: limit
          in: query
          schema: { type: integer, minimum: 1, maximum: 200, default: 50 }
        - name: cursor
          in: query
          schema: { type: string }
      responses:
        "200":
          description: Страница пользователей
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UserPage" }
        "401": { $ref: "#/components/responses/Problem" }
        "403": { $ref: "#/components/responses/Problem" }

  /v1/users/{userId}:
    parameters:
      - name: userId
        in: path
        required: true
        schema: { type: string }
    get:
      tags: [admin]
      operationId: access.getUser
      responses:
        "200":
          description: Пользователь
          content:
            application/json:
              schema: { $ref: "#/components/schemas/User" }
        "404": { $ref: "#/components/responses/Problem" }
    patch:
      tags: [admin]
      operationId: access.updateUser
      summary: Изменить роли и пространства пользователя (admin)
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UpdateUserRequest" }
      responses:
        "200":
          description: Обновлён
          content:
            application/json:
              schema: { $ref: "#/components/schemas/User" }
        "404": { $ref: "#/components/responses/Problem" }

"""

ACCESS_SCHEMAS = """    User:
      type: object
      required: [id, email, display_name, roles, spaces]
      properties:
        id: { type: string }
        email: { type: string, format: email }
        display_name: { type: string }
        roles:
          type: array
          items: { $ref: "#/components/schemas/Role" }
        spaces:
          type: array
          items: { type: string }
        created_at: { type: string, format: date-time }
        updated_at: { type: string, format: date-time }

    UserPage:
      type: object
      required: [items]
      properties:
        items:
          type: array
          items: { $ref: "#/components/schemas/User" }
        next_cursor: { type: string, nullable: true }

    UpdateUserRequest:
      type: object
      minProperties: 1
      properties:
        roles:
          type: array
          items: { $ref: "#/components/schemas/Role" }
        spaces:
          type: array
          items: { type: string }

"""

GATEWAY_ROUTES = """  - prefix: /v1/folders
    upstream: documents
    auth: user
    roles: { write: [admin], read: [editor, admin] }
    timeout_ms: 3000
  - prefix: /v1/users
    upstream: access
    auth: user
    roles: { all: [admin] }
    timeout_ms: 3000
"""


def main() -> int:
    patch("contracts/openapi/documents-service.yaml", [
        ("        current_version: { type: integer, minimum: 1 }\n", DOC_OWNER),
        ("        change_summary: { type: string, maxLength: 1000 }\n",
         "        department: { type: string, maxLength: 100 }\n        folder_id: { type: string }\n"),
        ("\n    DocumentVersion:\n", DOC_FOLDER_SCHEMAS),
        ("  /v1/spaces:\n", DOC_FOLDERS_PATHS),
        ("        - name: tag\n          in: query\n          schema: { type: string }\n",
         "        - name: folder_id\n          in: query\n          schema: { type: string }\n"
         "        - name: department\n          in: query\n          schema: { type: string }\n"),
        ("        acl:\n          type: array\n          items: { type: string }\n\n    Document:\n",
         "        acl:\n          type: array\n          items: { type: string }\n"
         "        department: { type: string, maxLength: 100 }\n"
         "        folder_id: { type: string, nullable: true }\n\n    Document:\n"),
    ])

    patch("contracts/openapi/access-service.yaml", [
        ("  /internal/v1/principals/{userId}/scope:\n", ACCESS_PATHS),
        ("    Principal:\n", ACCESS_SCHEMAS),
    ])

    for path in ("contracts/openapi/gateway-public.yaml", "services/gateway/app/public-api.yaml"):
        patch(path, [("  - prefix: /v1/search", GATEWAY_ROUTES)])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
