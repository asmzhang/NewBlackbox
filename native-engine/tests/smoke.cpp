#include "native_engine/session.hpp"
#include <cmath>
#include <iostream>
using namespace native_engine;
static Value i32(int n) { Value v; v.kind=Kind::I32; v.integer=n; return v; }
static void check(bool good, const char* what) { if(!good) throw std::runtime_error(what); }
int main(int argc, char** argv) {
    try {
        if(argc!=2) throw std::runtime_error("usage: engine-native-smoke /absolute/libengine_fixture.so");
        Session s;
        auto m=s.load(argv[1]);
        check(s.call(m,"fixture_initialized",Kind::I32,{}).integer==1,"constructor");
        check(s.call(m,"fixture_add",Kind::I32,{i32(40),i32(2)}).integer==42,"i32 ABI");
        Value wide; wide.kind=Kind::I64; wide.integer=0x100000001LL;
        check(s.call(m,"fixture_wide",Kind::I64,{wide}).integer==0x200000001LL,"i64 ABI");
        Value d; d.kind=Kind::F64; d.real=2.5;
        Value f; f.kind=Kind::F32; f.real=3;
        Value tail; tail.kind=Kind::I64; tail.integer=7;
        check(std::abs(s.call(m,"fixture_mix",Kind::F64,{i32(2),d,f,tail}).real-16.5)<1e-6,"mixed ABI");
        Value text; text.kind=Kind::CString; text.text="native-engine";
        check(s.call(m,"fixture_string_length",Kind::I32,{text}).integer==13,"cstring ABI");
        std::vector<Value> stack;
        for(int n=1;n<=10;++n) stack.push_back(i32(n));
        check(s.call(m,"fixture_stack",Kind::I32,stack).integer==55,"stack ABI");
        auto b=s.allocate(4);
        s.write(b,0,{1,2,3,4});
        Value ptr; ptr.kind=Kind::Pointer; ptr.pointer=s.address(b,0);
        check(s.call(m,"fixture_checksum",Kind::I32,{ptr,i32(4)}).integer==10,"buffer ABI");
        bool bad=false;
        try{s.read(b,3,2);}catch(const Error& e){bad=e.code=="OUT_OF_BOUNDS";}
        check(bad,"bounds diagnostic");
        s.release(b); bad=false;
        try{s.call(m,"fixture_checksum",Kind::I32,{ptr,i32(4)});}
        catch(const Error& e){bad=e.code=="INVALID_ARGUMENT";}
        check(bad,"stale pointer rejection"); bad=false;
        try{s.call(m,"missing_symbol",Kind::Void,{});}
        catch(const Error& e){bad=e.code=="SYMBOL_NOT_FOUND";}
        check(bad,"missing symbol diagnostic");
        s.reset(); bad=false;
        try{s.call(m,"fixture_add",Kind::I32,{i32(1),i32(2)});}
        catch(const Error& e){bad=e.code=="STALE_HANDLE";}
        check(bad && s.modules().empty() && s.buffers().empty(),"resource reset");
        std::cout<<"NATIVE_ENGINE_SMOKE_PASSED: constructor,i32,i64,mixed-FP,stack,cstr,buffer,bounds,stale-handle,reset\n";
        return 0;
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}

