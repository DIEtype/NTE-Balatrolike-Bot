import com.live2d.sdk.cubism.core.*;
import com.sun.net.httpserver.*;
import java.io.*;
import java.net.*;
import java.net.http.*;
import java.nio.*;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.*;

public final class StudioServer {
    private final Path folder;
    private final CubismMoc moc;
    private final CubismModel model;
    private final CubismDrawables draws;
    private final String meshInfo;
    private final int vertexFloats;
    private final HttpClient client = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).connectTimeout(Duration.ofMillis(450)).build();
    private static final Pattern POSE = Pattern.compile("\"pose\"\\s*:\\s*\"([a-z]+)\"");
    private static final Pattern REV = Pattern.compile("\"rev\"\\s*:\\s*(\\d+)");
    private static final Pattern AGE = Pattern.compile("\"age\"\\s*:\\s*([0-9.eE+-]+)");
    private static final List<String> STATES = List.of("idle","think","library","plan","ask","sl","win","stunned","ready","play");
    private final Map<String,byte[]> assets = new HashMap<>();
    private static final String VERSION = "{\"renderer\":\"rigid-cels-acting-v5\"}";

    StudioServer(Path directory) throws Exception {
        folder = directory;
        byte[] source = Files.readAllBytes(folder.resolve("Elyms-Studio.moc3"));
        if (!Live2DCubismCore.hasMocConsistency(source)) throw new IOException("Invalid Cubism model");
        moc = CubismMoc.instantiate(source);
        model = moc.instantiateModel();
        draws = model.getDrawables();
        for (CubismPartView part : model.getPartViews()) part.setOpacity(1);
        model.update();
        StringJoiner list = new StringJoiner(",", "[", "]");
        int length = 0;
        for (int i=0; i<draws.getCount(); i++) {
            String name = draws.getIds()[i];
            if (!name.matches("(Body|Head|EyePaint)_[A-Za-z]+")) throw new IOException("Unexpected drawable " + name);
            list.add("{\"name\":\"" + name + "\",\"uv\":" + Arrays.toString(draws.getVertexUvs()[i]) +
                ",\"indices\":" + Arrays.toString(draws.getIndices()[i]) + ",\"order\":" + model.getRenderOrders()[i] +
                ",\"rest\":" + Arrays.toString(draws.getVertexPositions()[i]) + "}");
            length += draws.getVertexPositions()[i].length;
        }
        vertexFloats = length;
        meshInfo = "{\"meshes\":" + list + ",\"origin\":" + Arrays.toString(model.getCanvasInfo().getOriginInPixels()) +
            ",\"size\":" + Arrays.toString(model.getCanvasInfo().getSizeInPixels()) +
            ",\"ppu\":" + model.getCanvasInfo().getPixelsPerUnit() + "}";
        System.out.println("Cubism meshes: " + draws.getCount() + ", vertices: " + length/2);
        for (String name:List.of("index.html","player.js","motion.js","acting.js","acting.json","geometry.js","style.css"))
            assets.put("/"+name, Files.readAllBytes(folder.resolve("viewer").resolve(name)));
        assets.put("/",assets.get("/index.html"));
        assets.put("/version.json",bytes(VERSION));
        assets.put("/correspondence.bin",Files.readAllBytes(folder.resolve("viewer/correspondence.bin")));
        assets.put("/atlas.png", Files.readAllBytes(folder.resolve("Elyms-Studio.2048/texture_00.png")));
        for (String pack:List.of("Study","React")) loadActingModel(pack);
    }

    private void loadActingModel(String pack) throws Exception {
        Path dir=folder.resolve("表演原画").resolve(pack);
        byte[] data=Files.readAllBytes(dir.resolve(pack+".moc3"));
        if(!Live2DCubismCore.hasMocConsistency(data)) throw new IOException("Invalid model: "+pack);
        try(CubismMoc source=CubismMoc.instantiate(data); CubismModel actor=source.instantiateModel()) {
            for(CubismPartView part:actor.getPartViews()) part.setOpacity(1);
            actor.update();
            CubismDrawables art=actor.getDrawables();
            StringJoiner list=new StringJoiner(",","[","]");
            for(int i=0;i<art.getCount();i++) {
                String id=art.getIds()[i];
                if(!id.matches("(Drawing|Front|Upper|Tuft|Key|Accent)_[A-Za-z]+[0-9]{2}")) throw new IOException("Unexpected mesh "+id);
                list.add("{\"name\":\""+id+"\",\"rest\":"+Arrays.toString(art.getVertexPositions()[i])+
                    ",\"uv\":"+Arrays.toString(art.getVertexUvs()[i])+",\"indices\":"+Arrays.toString(art.getIndices()[i])+"}");
            }
            assets.put("/"+pack+".json",bytes(list.toString()));
            var canvas=actor.getCanvasInfo();
            assets.put("/"+pack+".rig.json",bytes("{\"meshes\":"+list+
                ",\"origin\":"+Arrays.toString(canvas.getOriginInPixels())+
                ",\"size\":"+Arrays.toString(canvas.getSizeInPixels())+
                ",\"ppu\":"+canvas.getPixelsPerUnit()+"}"));
            System.out.println(pack+" acting meshes: "+art.getCount());
        }
        assets.put("/"+pack+".png",Files.readAllBytes(dir.resolve(pack+".2048/texture_00.png")));
    }

    private synchronized byte[] frame(float angle, float breath, float eye) {
        model.findParameterView("ParamAngleZ").setValue(angle);
        model.findParameterView("ParamBreath").setValue(breath);
        model.findParameterView("ParamEyeLOpen").setValue(eye);
        model.update();
        ByteBuffer out = ByteBuffer.allocate((vertexFloats + draws.getCount()) * 4).order(ByteOrder.LITTLE_ENDIAN);
        FloatBuffer floats = out.asFloatBuffer();
        floats.put(draws.getOpacities());
        for (float[] xy:draws.getVertexPositions()) floats.put(xy);
        return out.array();
    }

    private static float number(Map<String,String> query, String key, float lo, float hi) {
        float x = Float.parseFloat(query.getOrDefault(key,"0"));
        if (!Float.isFinite(x)) throw new IllegalArgumentException("invalid number");
        return Math.min(hi,Math.max(lo,x));
    }

    private void feed(HttpExchange exchange, Map<String,String> query) throws Exception {
        String port = query.getOrDefault("port", "18757");
        if (!Set.of("18756","18757").contains(port)) throw new IllegalArgumentException("unknown solver port");
        String after=query.getOrDefault("after","");
        String suffix=after.matches("[0-9]{1,12}") ? "?after="+after : "";
        HttpRequest request=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+"/state"+suffix))
            .timeout(Duration.ofSeconds(6)).GET().build();
        HttpResponse<String> reply;
        try { reply=client.send(request,HttpResponse.BodyHandlers.ofString()); }
        catch (IOException e) { send(exchange,503,"text/plain",bytes("offline")); return; }
        if(reply.statusCode()==204){ exchange.sendResponseHeaders(204,-1);return; }
        Matcher pose=POSE.matcher(reply.body()), rev=REV.matcher(reply.body()), age=AGE.matcher(reply.body());
        if(reply.statusCode()!=200 || !pose.find() || !rev.find() || !age.find() || !STATES.contains(pose.group(1))) {
            send(exchange,502,"text/plain",bytes("invalid state"));return;
        }
        // The solver publishes the rendered speech card and pose in one revision.
        send(exchange,200,"application/json",bytes(reply.body()));
    }

    private static String gaze() {
        try {
            var pointer=java.awt.MouseInfo.getPointerInfo();
            if(pointer==null) return "null";
            var bounds=pointer.getDevice().getDefaultConfiguration().getBounds();
            var p=pointer.getLocation();
            double x=(p.x-bounds.getCenterX())/(bounds.width*.5);
            double y=(p.y-bounds.getCenterY())/(bounds.height*.5);
            if(Math.max(Math.abs(x),Math.abs(y))<.14) return "null";
            String direction=Math.abs(x)>=Math.abs(y) ? (x<0 ? "left":"right") : (y<0 ? "up":"down");
            return "\"" + direction + "\"";
        } catch(java.awt.HeadlessException | SecurityException ex) { return "null"; }
    }

    private static byte[] bytes(String value){return value.getBytes(StandardCharsets.UTF_8);}
    private static void send(HttpExchange x,int code,String type,byte[] body) throws IOException {
        x.getResponseHeaders().set("Content-Type",type);
        x.getResponseHeaders().set("Cache-Control","no-store");
        x.sendResponseHeaders(code,body.length);
        x.getResponseBody().write(body);
    }

    private void route(HttpExchange x) throws IOException {
        try {
            String path=x.getRequestURI().getPath();
            Map<String,String> query=new HashMap<>();
            String raw=x.getRequestURI().getRawQuery();
            if (raw!=null) for (String pair:raw.split("&")) {
                String[] kv=pair.split("=",2);if(kv.length==2)query.put(kv[0], kv[1]);
            }
            if (!x.getRequestMethod().equals("GET")) {send(x,405,"text/plain",bytes("GET only"));return;}
            if(path.equals("/rig")) send(x,200,"application/json",bytes(meshInfo));
            else if(path.equals("/frame")) send(x,200,"application/octet-stream",frame(number(query,"z",-30,30),number(query,"b",0,1),number(query,"e",0,1)));
            else if(path.equals("/gaze")) send(x,200,"application/json",bytes(gaze()));
            else if(path.equals("/state")) feed(x,query);
            else if(assets.containsKey(path)){
                String mime=path.endsWith(".json")?"application/json":path.endsWith(".bin")?"application/octet-stream":path.endsWith(".png")?"image/png":path.endsWith(".js")?"text/javascript; charset=utf-8":path.endsWith(".css")?"text/css; charset=utf-8":"text/html; charset=utf-8";
                send(x,200,mime,assets.get(path));
            } else send(x,404,"text/plain",bytes("not found"));
        } catch(IllegalArgumentException ex){send(x,400,"text/plain",bytes("invalid parameter"));}
          catch(InterruptedException ex){Thread.currentThread().interrupt();send(x,503,"text/plain",bytes("interrupted"));}
          catch(Exception ex){System.err.println(ex);try{send(x,500,"text/plain",bytes("request failed"));}catch(IOException ignored){}}
        finally{x.close();}
    }

    public static void main(String[] args) throws Exception {
        int port=args.length>0?Integer.parseInt(args[0]):18863;
        String url="http://127.0.0.1:"+port+"/";
        boolean open=Arrays.asList(args).contains("--open");
        HttpServer http;
        try{http=HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"),port),10);}
        catch(BindException ex){
            if(!open)throw ex;
            boolean current=false;
            try {
                var check=HttpRequest.newBuilder(URI.create(url+"version.json")).timeout(Duration.ofSeconds(1)).build();
                var reply=HttpClient.newHttpClient().send(check,HttpResponse.BodyHandlers.ofString());
                current=reply.statusCode()==200 && reply.body().equals(VERSION);
            } catch(IOException ignored) {}
            if(!current) {
                if(port>=18870)throw new IOException("桌宠预览端口均在使用中",ex);
                main(new String[]{Integer.toString(port+1),"--open"});return;
            }
            java.awt.Desktop.getDesktop().browse(URI.create(url));return;
        }
        StudioServer app=new StudioServer(Path.of("."));
        http.createContext("/",app::route);
        http.setExecutor(Executors.newFixedThreadPool(6));
        http.start();
        System.out.println(url);
        if(open) java.awt.Desktop.getDesktop().browse(URI.create(url));
    }
}
