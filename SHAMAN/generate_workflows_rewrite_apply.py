"""S04: generate the internal-only, seven-node WordPress rewrite apply workflow."""
import json
from pathlib import Path
import generate_workflows as gw

FILENAME = "SHAMAN_Rewrite_Apply.json"
WORKFLOW_ID = "shaman_rewrite_apply"
WORKFLOW_NAME = "SHAMAN_Rewrite_Apply"

# Fixed node IDs and graph. Only trusted site settings are injected at generation.
SPEC = r'''{
  "name": "SHAMAN_Rewrite_Apply",
  "nodes": [
    {
      "parameters": {
        "inputSource": "passthrough"
      },
      "id": "00000401-0000-4000-a000-000000000401",
      "name": "R3: Apply Input",
      "type": "n8n-nodes-base.executeWorkflowTrigger",
      "typeVersion": 1.1,
      "position": [
        0,
        0
      ]
    },
    {
      "parameters": {
        "authentication": "serviceAccount",
        "resource": "sheet",
        "operation": "read",
        "documentId": {
          "__rl": true,
          "value": "__ENV:SHAMAN_QUEUE_SPREADSHEET_ID__",
          "mode": "id"
        },
        "sheetName": {
          "__rl": true,
          "value": "サイト登録",
          "mode": "name"
        },
        "options": {
          "dataLocationOnSheet": {
            "values": {
              "rangeDefinition": "specifyRange",
              "headerRow": 1,
              "firstDataRow": 2
            }
          }
        }
      },
      "id": "00000402-0000-4000-a000-000000000402",
      "name": "Sites: Read Registry",
      "type": "n8n-nodes-base.googleSheets",
      "typeVersion": 4.5,
      "position": [
        220,
        0
      ],
      "credentials": {
        "googleApi": {
          "id": "__ENV:SHAMAN_GOOGLE_SHEETS_CREDENTIAL_ID__",
          "name": "Google / Sheets"
        }
      },
      "alwaysOutputData": true,
      "executeOnce": true,
      "onError": "continueRegularOutput"
    },
    {
      "parameters": {
        "jsCode": "const requests = $('R3: Apply Input').all(0, -1);\nconst req = requests.length === 1 ? (requests[0].json || {}) : {};\nconst uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;\nconst requestId = typeof req.requestId === 'string' && uuid.test(req.requestId) ? req.requestId : null;\nconst validId = n => Number.isSafeInteger(n) && n > 0;\nconst d = { requestId, targetWpPostId: validId(req.targetWpPostId) ? req.targetWpPostId : null,\n  draftPostId: validId(req.draftPostId) ? req.draftPostId : null, updated: false, trashed: false, updateAttempted: false };\nconst stop = error => [{json:{...d, done:true, stage:'input', error, needsReview:false}}];\nif (requests.length !== 1 || !requestId) return stop('R3_INVALID_REQUEST_ID');\nif (!d.targetWpPostId || !d.draftPostId || d.targetWpPostId === d.draftPostId) return stop('R3_INVALID_POST_IDS');\nconst siteId = typeof req.siteId === 'string' ? req.siteId.trim().toLowerCase() : '';\nconst domain = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/;\nconst registry = $input.all().map(it => it.json || {});\nif (registry.some(r => r.error)) return stop('R3_REGISTRY_READ_FAILED');\nif (!domain.test(siteId) || !registry.some(r => String(r.SITE_ID || '').trim().toLowerCase() === siteId)) return stop('R3_SITE_NOT_REGISTERED');\nconst SITES = __SITES__;\nconst config = Object.prototype.hasOwnProperty.call(SITES, siteId) ? SITES[siteId] : {};\nconst metaKey = config.META_KEY || 'st_description';\nreturn [{json:{...d, siteId, wpUrl:'https://' + siteId, metaKey, stage:'readDraft', done:false}}];"
      },
      "id": "00000403-0000-4000-a000-000000000403",
      "name": "Apply: Validate",
      "type": "n8n-nodes-base.code",
      "typeVersion": 2,
      "position": [
        440,
        0
      ]
    },
    {
      "parameters": {
        "conditions": {
          "options": {
            "caseSensitive": true,
            "leftValue": "",
            "typeValidation": "strict",
            "version": 1
          },
          "conditions": [
            {
              "id": "apply-done",
              "leftValue": "={{ $json.done === true }}",
              "rightValue": "",
              "operator": {
                "type": "boolean",
                "operation": "true",
                "singleValue": true
              }
            }
          ],
          "combinator": "and"
        },
        "options": {}
      },
      "id": "00000404-0000-4000-a000-000000000404",
      "name": "Apply: Done?",
      "type": "n8n-nodes-base.if",
      "typeVersion": 2,
      "position": [
        660,
        0
      ]
    },
    {
      "parameters": {
        "method": "={{ $json.stage === \"update\" ? \"POST\" : $json.stage === \"trash\" ? \"DELETE\" : \"GET\" }}",
        "url": "={{ $json.wpUrl + \"/wp-json/wp/v2/posts/\" + ([\"readDraft\",\"recheckDraft\",\"verifyDraft\",\"trash\"].includes($json.stage) ? $json.draftPostId : $json.targetWpPostId) + \"?context=edit\" }}",
        "authentication": "genericCredentialType",
        "genericAuthType": "httpBasicAuth",
        "sendBody": "={{ $json.stage === \"update\" }}",
        "specifyBody": "json",
        "jsonBody": "={{ $json.wpBody }}",
        "options": {
          "timeout": 60000,
          "redirect": {
            "redirect": {
              "followRedirects": false
            }
          },
          "response": {
            "response": {
              "neverError": true,
              "fullResponse": true
            }
          }
        }
      },
      "id": "00000405-0000-4000-a000-000000000405",
      "name": "WP: Apply Request",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [
        880,
        180
      ],
      "credentials": {
        "httpBasicAuth": {
          "id": "__ENV:SHAMAN_WORDPRESS_MULTISITE_CREDENTIAL_ID__",
          "name": "SHAMAN / WordPress / MultiSite"
        }
      },
      "onError": "continueRegularOutput",
      "alwaysOutputData": true
    },
    {
      "parameters": {
        "jsCode": "const d = $('Apply: Done?').first(1, -1).json;\nconst incoming = $input.all();\nconst response = incoming.length === 1 ? incoming[0].json || {} : {};\nconst body = response.body || {};\nconst success = !response.error && Number.isInteger(response.statusCode) && response.statusCode >= 200 && response.statusCode < 300;\nconst validId = n => Number.isSafeInteger(n) && n > 0;\nconst marker = '【リライト】元記事ID ' + d.targetWpPostId + ' ';\nfunction stop(error, needsReview = d.updateAttempted || d.updated) {\n  return [{json:{...d, done:true, error, needsReview}}];\n}\nfunction go(stage, extra = {}) { return [{json:{...d, ...extra, stage, done:false}}]; }\nfunction errorCode() {\n  const code = typeof body.code === 'string' ? body.code : '';\n  return response.error ? 'transport_error' : String(response.statusCode || 'no_response') + (code ? ':' + code.slice(0,100) : '');\n}\nfunction fields(p) {\n  if (!p || typeof p.title?.raw !== 'string' || !p.title.raw.trim() ||\n      typeof p.content?.raw !== 'string' || !p.content.raw.trim() ||\n      !p.meta || !Object.prototype.hasOwnProperty.call(p.meta,d.metaKey) ||\n      typeof p.meta[d.metaKey] !== 'string' || !Number.isSafeInteger(p.featured_media) || p.featured_media < 0 ||\n      !Array.isArray(p.categories) || !p.categories.every(validId)) return null;\n  return {title:p.title.raw, content:p.content.raw, meta:{[d.metaKey]:p.meta[d.metaKey]},\n    featured_media:p.featured_media,categories:[...p.categories].sort((a,b)=>a-b)};\n}\nfunction same(a,b) { return !!a && !!b && JSON.stringify(a) === JSON.stringify(b); }\nfunction draftFields(p) {\n  if (p.id !== d.draftPostId || p.type !== 'post' || p.status !== 'draft') return null;\n  const f = fields(p);\n  if (!f || !f.title.startsWith(marker) || !f.title.slice(marker.length).trim()) return null;\n  return {...f,title:f.title.slice(marker.length)};\n}\nfunction identity(p) {\n  if (p.id !== d.targetWpPostId || p.type !== 'post' || p.status !== 'publish' ||\n      typeof p.slug !== 'string' || !p.slug || typeof p.link !== 'string' || !p.link.startsWith(d.wpUrl+'/')) return null;\n  return {id:p.id,slug:p.slug,link:p.link,status:p.status};\n}\nif (!success) return stop('R3_APPLY_HTTP_FAILED:' + d.stage + ':' + errorCode());\nswitch (d.stage) {\n  case 'readDraft': {\n    const desired = draftFields(body);\n    if (!desired) return stop('R3_INVALID_DRAFT_OR_MARKER');\n    return go('readTarget',{desired});\n  }\n  case 'readTarget': {\n    const target = identity(body), original = fields(body);\n    if (!target || !original) return stop('R3_INVALID_PUBLISHED_TARGET');\n    // An earlier update may have succeeded without its trash operation. Never repeat an ambiguous mutation.\n    if (same(original,d.desired)) return stop('R3_TARGET_ALREADY_MATCHES_DRAFT',true);\n    return go('recheckDraft',{target,original});\n  }\n  case 'recheckDraft':\n    if (!same(draftFields(body),d.desired)) return stop('R3_DRAFT_CHANGED_BEFORE_UPDATE',true);\n    return go('recheckTarget');\n  case 'recheckTarget':\n    if (!same(identity(body),d.target) || !same(fields(body),d.original)) return stop('R3_TARGET_CHANGED_BEFORE_UPDATE',true);\n    return go('update',{updateAttempted:true,wpBody:JSON.stringify(d.desired)});\n  case 'update':\n    if (!same(identity(body),d.target) || !same(fields(body),d.desired)) return stop('R3_UPDATE_RESPONSE_UNCONFIRMED',true);\n    return go('verifyTarget');\n  case 'verifyTarget':\n    if (!same(identity(body),d.target) || !same(fields(body),d.desired)) return stop('R3_UPDATE_READBACK_MISMATCH',true);\n    return go('verifyDraft',{updated:true});\n  case 'verifyDraft':\n    if (!same(draftFields(body),d.desired)) return stop('R3_DRAFT_CHANGED_AFTER_UPDATE',true);\n    return go('trash');\n  case 'trash':\n    if (body.id !== d.draftPostId || body.type !== 'post' || body.status !== 'trash') return stop('R3_TRASH_UNCONFIRMED',true);\n    return [{json:{...d, done:true, stage:'applied', updated:true, trashed:true, error:null, needsReview:false}}];\n  default:\n    return stop('R3_UNKNOWN_APPLY_STAGE',true);\n}"
      },
      "id": "00000406-0000-4000-a000-000000000406",
      "name": "Apply: Advance",
      "type": "n8n-nodes-base.code",
      "typeVersion": 2,
      "position": [
        1100,
        180
      ]
    },
    {
      "parameters": {
        "jsCode": "const d = $input.first().json;\nconst ok = d.done === true && d.stage === 'applied' && d.updated === true && d.trashed === true && !d.error;\nreturn [{json:{requestId:d.requestId,executionId:String($execution.id),siteId:d.siteId || null,\n  targetWpPostId:d.targetWpPostId,draftPostId:d.draftPostId,ok,stage:d.stage,\n  updated:d.updated === true,trashed:d.trashed === true,updateAttempted:d.updateAttempted === true,\n  needsReview:d.needsReview === true, targetLink:d.target?.link || null,\n  error:ok ? null : (d.error || 'R3_APPLY_UNCONFIRMED')}}];"
      },
      "id": "00000407-0000-4000-a000-000000000407",
      "name": "Apply: Result",
      "type": "n8n-nodes-base.code",
      "typeVersion": 2,
      "position": [
        880,
        -180
      ]
    }
  ],
  "pinData": {},
  "connections": {
    "R3: Apply Input": {
      "main": [
        [
          {
            "node": "Sites: Read Registry",
            "type": "main",
            "index": 0
          }
        ]
      ]
    },
    "Sites: Read Registry": {
      "main": [
        [
          {
            "node": "Apply: Validate",
            "type": "main",
            "index": 0
          }
        ]
      ]
    },
    "Apply: Validate": {
      "main": [
        [
          {
            "node": "Apply: Done?",
            "type": "main",
            "index": 0
          }
        ]
      ]
    },
    "Apply: Done?": {
      "main": [
        [
          {
            "node": "Apply: Result",
            "type": "main",
            "index": 0
          }
        ],
        [
          {
            "node": "WP: Apply Request",
            "type": "main",
            "index": 0
          }
        ]
      ]
    },
    "WP: Apply Request": {
      "main": [
        [
          {
            "node": "Apply: Advance",
            "type": "main",
            "index": 0
          }
        ]
      ]
    },
    "Apply: Advance": {
      "main": [
        [
          {
            "node": "Apply: Done?",
            "type": "main",
            "index": 0
          }
        ]
      ]
    }
  },
  "active": false,
  "settings": {
    "executionOrder": "v1",
    "saveDataSuccessExecution": "all",
    "saveDataErrorExecution": "all",
    "saveManualExecutions": true,
    "timezone": "Asia/Tokyo"
  },
  "meta": {
    "instanceId": "c4e229d83a32942a2a030f2eab91ddd6d27c0043e6686616ed608588c9eeb759"
  },
  "id": "shaman_rewrite_apply",
  "tags": []
}'''

def build_workflow():
    workflow = json.loads(SPEC)
    # Reuse the production registry node configuration rather than hardcode a second spreadsheet contract.
    registry = next(n for n in gw.buildWorkflow()["nodes"] if n["name"] == "Sites: Read Registry")
    old = workflow["nodes"][1]
    registry.update(id=old["id"], position=old["position"], onError="continueRegularOutput")
    workflow["nodes"][1] = registry
    node = next(n for n in workflow["nodes"] if n["name"] == "Apply: Validate")
    node["parameters"]["jsCode"] = node["parameters"]["jsCode"].replace(
        "__SITES__", json.dumps(gw.load_sites(), ensure_ascii=False, separators=(",", ":")))
    return workflow

if __name__ == "__main__":
    path = Path(gw.OUT) / FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_workflow(), ensure_ascii=False, indent=2), encoding="utf-8")
    print("Generated:", FILENAME)
